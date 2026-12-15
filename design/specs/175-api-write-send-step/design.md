# Design: Send every Api write through one step that builds its recorded description

**Date:** 2026-12-14
**Status:** built
**Mode:** sketch
**Issues:** #4738
**Prior art:** design/research/2026-12-14-api-write-send-step/prior-art.md, design/research/2026-12-11-test-double-call-vocabulary/prior-art.md, design/research/2026-12-04-test-api-double/research.md

## Summary

Each named `Api` write handles four jobs inline: building the wire payload, building its telemetry description through `begin_write`, picking a transport, and resolving the telemetry record by hand on every path. The writes are `_call_service` and `_fire_event` in `src/hassette/api/service_calls.py`, `_set_state` and `delete_entity` in `src/hassette/api/entity_data.py`, and `HelperClient.create`/`update`/`delete` in `src/hassette/api/helpers.py`. The rules for what the caller sees are split up:
- The transports raise `CommandNotSentError`, `CommandRejectedError` and `OutcomeUnknownError` (`src/hassette/api/api.py`).
- A rejected fire-and-forget write is logged as a WARNING inside `ApiWriteHandle.resolve` (`src/hassette/core/api_write_recorder.py`).

A test double can therefore only copy those rules or decode wire dicts. The issue and the seam audit (`design/audits/2026-12-11-testing-milestone-seams/api.md`, SEAM-1) describe the drift that results.

This change gives every write two things:
- **A typed, frozen description**, built by the write method. It holds kind, operation, normalized target, recorded data and wire request; the wire request's type, and a WebSocket request's `wait` flag, say how it is sent. Its type and home are D2.
- **One send helper**, `Api.send_write(write: ApiWrite, *, prepare: Callable[[], Awaitable[WireRequest]] | None = None, on_rejected: Callable[[CommandRejectedError, WsRequest], Exception] | None = None) -> Any` (D5). It has no leading underscore, like the transports, and like them is documented as unsupported for app code. It:
  - starts the record (`begin_write` moves inside it),
  - always passes `retry_on_timeout=False` for a waited WebSocket write, so every write is sent once,
  - runs the write's optional pre-send read (D3),
  - sends over the existing transport the wire request names (`ws_send_json` for a `WsRequest` with `wait=False`, `ws_send_and_wait` for one that waits, `rest_request` for a `RestRequest`),
  - resolves the record on every caller-side path, deriving `fire_and_forget` for `begin_write` as "a `WsRequest` with `wait=False`" (today's `not (return_response or wait_for_ack)`),
  - passes `record=None` through to the transport when `begin_write` returns `None`, so unrecorded writes keep today's untracked `send_json` path,
  - when `on_rejected` is given, maps a `CommandRejectedError` raised by the transport call (never one raised by `prepare`) through it, using the final WebSocket request (`WsRequest`), and raises the result chained to the original,
  - returns `None` for a WebSocket write that doesn't wait, the reply dict for one that does, and for a REST write either the parsed body or the response (below).

How each write is sent: `call_service` is a `WsRequest` with `wait=bool(return_response or wait_for_ack)`; waiting with or without response data is the payload's own `return_response`. `fire_event` and the three helper writes are waited `WsRequest`s. `set_state` and `delete_entity` are `RestRequest`s.

The REST arm keeps today's ordering exactly. The REST wire request carries method, path, body and a `parse_json` flag:
- **`set_state`** (`parse_json=True`): the POST and `await response.json()` run inside one mapped span, so a parse failure still maps through the REST failure mapping. Success resolves with `context_id_of(body)`, and the body is returned.
- **`delete_entity`** (`parse_json=False`): success resolves as soon as the request returns, and the response comes back, so the method's 204 check and `RuntimeError` still run after a `success` row, as today.

The caller-visible rules stay where they are today:
- the transports' raises,
- the fire-and-forget WARNING in `ApiWriteHandle.resolve`, which fires only for recorded writes,
- the "sent or not" split: `ws_send_and_wait`/`ws_send_json` keep their `record=` parameter and resolve `not_sent` only for their own "not connected" refusal; once a write reaches `WebsocketService`, its pending-reply entry also records `not_sent` when the frame never goes out (`PendingResponses.resolve_unsent`, chosen in ship-time challenge Finding 12), so no caller infers it from an exception's class,
- the REST exception-to-outcome mapping (`ApiWriteHandle.resolve_rest_failure`), which only `send_write` calls.

The override point a test double needs is deferred to #1347 (D1).

Write methods keep their public signatures and their per-method reply parsing:
- `ServiceResponse(**resp)`,
- helper record validation and `_expect_dict`,
- `set_state` returning the POST body,
- `delete_entity`'s 204 check and `RuntimeError`,
- the helper `CommandRejectedError` rewrap, which adds field names only and keeps values off the message. It moves into a small function in `api/helpers.py` that takes the rejection and the wire request it was sent with. The three helper writes pass it to `send_write` as `on_rejected`, so it applies only to the transport's rejection and takes `update`'s field names from the merged payload `prepare` built. `update`'s not-found error from `prepare` keeps its unwrapped message. The helper list read in `fetch_stored_items` (`list` and `update`'s pre-read) keeps the rewrap by calling that same function, so there is one implementation. The rewrap's field names are the payload's keys minus `type`, and its domain and operation come from `type`, matching today's message. A helper write's `WireRequest` payload is `type=f"{domain}/{op}"` plus its fields.

`write_outcomes.py` is deleted (D2). Its three guards end up in these places:
- `resolve_unsent`'s job splits by where "not sent" is known: `Api.ws_send_*` for no connection, `PendingResponses.resolve_unsent` when the frame fails to go out, and `send_write` when `prepare` fails.
- The `resolve_rest_failure` wrapper is replaced by `send_write` calling `ApiWriteHandle.resolve_rest_failure` directly.
- `read_before_write` becomes `send_write`'s handling of `prepare` (D3).

`src/hassette/api/REVIEW.md`'s "Write Records" question is rewritten around `send_write`. Today it says every write calls `begin_write()`, passes `record=` and uses `resolve_unsent()` from `write_outcomes.py`, and none of that will be true. Its "Write Call Sites and Re-send" question, which named the old helper-write path, is updated too: helper writes now go through `send_write`, which always sends waited writes with `retry_on_timeout=False`.

`send_write` is a public async `Api` method, so two registries that sort `Api`'s methods must list it as internal, beside the transports:
- `KNOWN_READ_METHODS` in `tests/unit/test_recording_api_write_parity.py`, which otherwise demands that `RecordingApi` implement it;
- the transport exclusions in `tests/unit/test_forgotten_await_completeness.py`.

The sync-facade codegen wraps every public async `Api` method, internal transports included: `INTERNAL_METHODS` filters only sync methods, a known asymmetry recorded in `codegen/src/hassette_codegen/sync_facade/REVIEW.md`. So `send_write` gets a generated wrapper in `api/sync.py` and `testing/_sync_facade.py`, as `ws_send_and_wait`/`ws_send_json` have today. The build regenerates both facades and carries the `ApiWrite`/`WireRequest` imports they need.

**Out of scope:**
- `RecordingApi` and its records, and the `isinstance` recording guard in `App.__init__` (D4). Making the double an `Api` subclass, cutting the override seam D1 defers, and the `turn_on`→`call_service` vocabulary change, belong to #1347's sketch, together with #1352 and #1348.
- The read primitives.
- #1349, #1350 and #1351.
- Any change to `api_writes` rows or spec 149's semantics.

#4738's body still lists acceptance criteria that this split moves to #1347: `FakeApi` recording the production description, equal records for equivalent spellings, the assertion shorthand, and the vocabulary docs and migration guidance. They are restated on #1347 before the PR opens, together with D4's guard and the 2026-12-14 probe result (Assumed).

## Posture

- **Failure handling:** fail loudly. What production apps see is unchanged: the same return, raise or WARNING for every way a write is sent and every outcome. Logic moves; behavior doesn't.
- **Compatibility:** production `Api` public method signatures, `api_writes` rows (including `sent_ts`'s meaning) and the wire schema stay identical. The internal transports (`ws_send_json`, `ws_send_and_wait`, `rest_request`), `begin_write` and `write_outcomes.py` may change freely, since they are documented as unsupported for app code. The test-double contract doesn't change in this PR.
- **Scope:** minimal, writes only. It covers the description and the send step (the internal send helper, D1 and D5). The caller-visible outcome mapping stays where it is. The double, the read primitives, #1349, #1350, #1351 and spec 149's semantics are out.
- **Rollout:** ship it outright in one PR with a `refactor:` title. No flag.
- **Hardening:** project defaults. Behaviors are pinned before the move and shown unchanged after it:
  - each write's telemetry row and caller-visible outcome;
  - the `not_sent` row for a failed pre-read;
  - an unanswered pre-read re-raised as `CommandNotSentError`;
  - helper `update`'s not-found row and `CommandRejectedError(code="not_found")`;
  - the rejected fire-and-forget WARNING, for recorded writes only;
  - REST `success` with its `context_id`, `rejected`, `connection_lost`, and a body-parse failure;
  - `delete_entity`'s `success` row before its 204 check;
  - a `SecretStr` staying masked in the record and absent from `ApiWrite`'s repr;
  - a sent write's `OutcomeUnknownError` propagating unchanged (not rewritten as `CommandNotSentError`);
  - `set_state`'s GET returning 404, treated as no current attributes, then the POST;
  - with no recording owner (`begin_write` returns `None`), every write still sends and returns as today;
  - helper `update`'s not-found message is unchanged, and a helper transport rejection still carries the field-names-only message.
- **Altitude:** `build`. One session builds it, and the ledger cites files.

## Decisions

### D1: Does this PR cut the "what Home Assistant did" seam a test double overrides, or only consolidate the write path?

**Situation:** The issue's end goal is one place where a future `FakeApi(Api)` (#1347) says what HA did, while production turns that into the record outcome and the caller's result. Today that turning is spread across three places:
- `websocket_io.send_and_wait`'s raises,
- `ApiWriteHandle.resolve`'s fire-and-forget WARNING,
- `resolve_rest_failure`.

The first draft of this decision ratified an `exchange(write, on_answer)` seam. The sketch challenge (Findings 1–6, `review-log.jsonl`) showed its contract can't be settled without its consumer:
- **Two answer channels.** It carried one answer on two channels (raise plus `on_answer`), which a fake would have to keep consistent.
- **REST unspecified.** It didn't say what the REST arm returns or where body parsing sits relative to `success`.
- **Contradictory WARNING rule.** Its fire-and-forget WARNING rule contradicted the posture.
- **Guessing "sent".** It moved the "sent or not" guess away from the transport that knows.

**Deciding factor:** ship the consolidation that has value today, and shape the hard-to-reverse seam next to the fake that uses it.

**Options:**
- **A: Single typed answer now.** `exchange(write)` returns one value: `Answered(reply) | Rejected(code, msg) | Lost | NotSent`. The send step maps that value to both the record outcome and the caller's result. Late replies stay internal to production.
- **B: Defer the seam; consolidate now.** An internal send helper (named and placed by D5) owns `begin_write`, the pre-send read (D3), the transport call and record resolution on every path. The caller-visible rules stay where they are today. #1347's sketch turns the helper's transport call into the override point, alongside the fake, starting from this ledger's challenge Findings 2, 4 and 6.
- **C: Probe first.** Write a throwaway `FakeApi.exchange` against A's contract, then choose A or B.

| | A | B | C |
|---|---|---|---|
| Record guards consolidated now | Yes | Yes | Yes, after the probe |
| Seam shaped next to a real fake | No | Yes, in #1347 | Partly, a throwaway |
| Challenge Findings 2, 4, 6 | Fixed by design | Don't arise; handed to #1347 | Tested |
| PR size and risk | Largest | Smallest | Medium, after a delay |
| Risk of redoing the seam in #1347 | Medium | None | Low to medium |
| What peers do | botocore and Stripe shaped their seam alongside their doubles | Same, done with the double | Same |

**Recommendation:** B. The consolidation is what has value now. The seam's contract depends on how #1347's fake and #1351's configured outcomes want to answer, which neither has decided. The send helper leaves #1347 one place to cut the seam below the caller-visible mapping (prior art Pattern 4), and that seam covers the write half only. A fake for `set_state` and helper `update` also has to answer their pre-send reads through the read primitives.
**Pick A instead if** you want #1347 to inherit a finished seam and accept designing it without the fake. **Pick C instead if** you want evidence before choosing between A and B.
**Reversibility:** easy for B. The helper is internal and documented as unsupported for app code.
**Ratified:** Chose B, an internal send helper that consolidates record handling now while the override seam is deferred to #1347, over a single-typed-answer `exchange` seam now (A) or a throwaway probe first (C), so the hard-to-reverse seam is shaped beside the fake that uses it, accepting that the "fake can't drift" payoff waits for #1347. Chosen by the user in the sketch challenge's convergence Finding 1, replacing the earlier `exchange(write, on_answer)` ratification.

### D2: What is the description type, and where does it live?

**Situation:** Each write needs one value holding:
- `kind` (`ApiWriteKind`) and `operation`,
- the normalized `target` (`service_call_target`),
- the recorded `data`, which comes from the caller's own payload so a `SecretStr` stays masked (spec 149, `#3998`),
- how it is sent (a WebSocket write's `wait` flag),
- the wire request (`WireRequest`: the unwrapped WebSocket payload, or REST method, path, body and `parse_json`). It is `None` for the two read-first writes, whose `prepare` callable returns it (D3).

Recorded data and wire payload differ on purpose: secrets are unwrapped only on the wire, and `set_state` and helper `update` send a merged body while recording the caller's change. The pieces live in three places today: normalization in `write_targets.py`, guards in `write_outcomes.py`, and `begin_write`'s keyword arguments. #1349 later wants `ApiCall` to be this value, but that's #1349's call, not this PR's.

**Deciding factor:** one home for "what a write is", which the send step, the recorder and later the fake all read.

**Options:**
- **A: Frozen, slotted `ApiWrite` dataclass in a new `src/hassette/api/writes.py`.** The module absorbs `write_targets.py` (target normalization; deleted, callers moved). `write_outcomes.py` is deleted rather than absorbed. Its guards move inline into the transports and `send_write` (Summary). The module also holds `WireRequest`, the union of `WsRequest(payload, wait)` and `RestRequest(method, path, body, parse_json)`; the request's type and `wait` flag are the only record of how a write is sent. There are no per-kind constructors: each write body builds its `ApiWrite` directly. The wire request is a field declared `field(repr=False, compare=False)`, so a repr, an assertion diff or a log never prints its unwrapped secrets. The pre-send read is not a field; it's an argument to the send step (D3), so the description stays a plain value.
- **B: Same dataclass, but keep `write_targets.py` and `write_outcomes.py` as they are**, with the type in its own module.
- **C: Keep keyword arguments.** The send step takes `begin_write`'s parameters plus payload and delivery, with no new type.

| | A | B | C |
|---|---|---|---|
| One place answers "what is a write" | Yes | Three modules | No |
| Value a fake or #1349 can reuse | Yes | Yes | No |
| Diff size | Medium | Small | Smallest |
| Dead modules left | None | `write_outcomes.py` mostly unused | Guards still used |
| New API surface | None | None | None |
| What peers do | NetDaemon `CallServiceCommand`, botocore (operation, params) | Same | hass-client, AppDaemon (dicts) |

**Recommendation:** A, because a write's description and its normalization are one concept. Once the per-site guards go, what's left of `write_outcomes.py` is three one-line uses that read better inline. NetDaemon and botocore both carry a typed command.
**Pick B instead if** you'd rather keep this PR's diff to the send step and tidy the modules separately. **Pick C instead if** you expect #1349 to reject a shared type anyway.
**Reversibility:** easy (internal names).
**Ratified:** Chose A, a frozen `ApiWrite` in a new `api/writes.py` that absorbs `write_targets.py`, with `write_outcomes.py` deleted and no per-kind constructors, over a type beside the old modules (B) or keyword arguments (C), so one module answers what a write is with no API surface that nothing reads yet, accepting a module move in the same PR. Constructors dropped and `write_outcomes.py` deleted rather than absorbed by the user in sketch challenge Finding 10. The separate delivery-mode field was dropped by the user in ship-time challenge Finding 2, in favor of a `wait` flag on `WsRequest`, so the wire request is the one owner of how a write is sent and no guard has to keep two owners in agreement.

### D3: How do the writes that read first fit the send step?

**Situation:** `_set_state` GETs the current attributes and merges them, because HA's POST replaces the attribute set. `HelperClient.update` reads `<domain>/list` and merges the stored record, and raises `CommandRejectedError(code="not_found")` without sending when the helper is missing. Today both begin their record *before* the read. A failed read resolves `not_sent`, and a read with no answer is re-raised as `CommandNotSentError` (`read_before_write`). The helper-not-found path also records `not_sent`. Spec 149's `not_sent` decision depends on this: a write tried during an outage keeps its row. No peer folds a read into its dispatch step (prior art Pattern 5).

**Deciding factor:** keep today's rows (posture), with one owner per row.

**Options:**
- **A: The send step takes an optional pre-send callable**, for example `prepare: Callable[[], Awaitable[WireRequest]]`. It runs after the record begins and before the transport call, and returns the final wire request; the description's own wire-request field is `None` for these two writes. The method still owns *what* to read and how to merge. Its error handling wraps only the `await prepare()` call, never the transport call that follows. Any failure there resolves `not_sent`, whatever its class, and an `OutcomeUnknownError` from it is re-raised as `CommandNotSentError` (chained), as `read_before_write` does today. Helper `update`'s not-found check lives inside its `prepare`: it raises `CommandRejectedError(code="not_found")` there, which resolves `not_sent` and propagates unchanged. A sent write's `OutcomeUnknownError` from the transport still propagates unchanged.
- **B: The method reads first, then calls the send step with the merged request.** On a read failure it calls a second send-step entry point that records `not_sent` and re-raises.
- **C: The method reads first and records nothing if the read fails.** That drops today's `not_sent` row for a failed pre-read, a spec 149 semantic change.

| | A | B | C |
|---|---|---|---|
| Rows unchanged | Yes | Yes | No |
| Owners per row | One (send step) | One, two entry points | One |
| Read logic stays in the method | Yes | Yes | Yes |
| Send step surface | One method, one optional arg | Two methods | One method |
| What peers do | No peer records; peers keep the read in the method | Same | Same |

**Recommendation:** A, because it keeps the rows and a single path through the send step, and the read stays in the method as every peer does it.
**Pick B instead if** a callback argument reads worse to you than a second entry point. **Pick C instead if** you decide the pre-read `not_sent` rows aren't worth keeping (that reopens spec 149, so it's out under this posture).
**Reversibility:** easy.
**Ratified:** Chose A, an optional pre-send callable the send step runs inside the open record, over a second "record unsent" entry point (B) or dropping the row on a failed read (C), so today's `not_sent` rows for failed pre-reads survive with one owner and one path through the send step, accepting a callback argument on the send step.

### D4: What happens to the `isinstance(self.api, Api)` guard around `record_writes_for` in `App.__init__`?

**Situation:** Spec 149 makes write recording opt-in: `App.__init__` (`src/hassette/app/app.py`) calls `self.api.record_writes_for(app_key, instance_name)`, so only an app's own `Api` records. The framework's `Hassette._api` and the test double never get the call. The call is wrapped in `if isinstance(self.api, Api)` only because `AppTestHarness` injects `RecordingApi` through `api_factory`. `RecordingApi` isn't an `Api`, and its `__getattr__` raises `NotImplementedError` for undefined public names such as `record_writes_for`. The guard therefore protects the double alone. It stops working once #1347 makes the double an `Api` subclass: the probe showed `record_writes_for` then turns recording on, and the first write fails on the harness's unwired `ApiWriteRecorder`.

**Deciding factor:** keep this PR scoped to writes, and change the guard in the PR whose double breaks it.

**Options:**
- **A:** Remove the guard. `App` always calls `record_writes_for`, and `RecordingApi` defines it as a documented no-op. #1347's `FakeApi(Api)` keeps that override.
- **B:** Remove the call. `Api` derives its owner from its parent `App` at write time, and `record_writes_for` and the guard are deleted. That means a duck-typed parent check, because `App` can't be imported in `api` (circular).
- **C:** Defer. Leave the guard, and #1347 restates it against the real `FakeApi(Api)`, with A and the probe result as its starting point.

| | A | B | C |
|---|---|---|---|
| Runtime type check removed | Yes | Yes | No |
| Where "doubles don't record" lives | The double | Parent shape | `App`'s guard |
| Ready for `FakeApi(Api)` | Yes | Fake must still opt out | No, breaks |
| Change size | Two lines | Medium | None |
| Scope stays "writes only" | No | No | Yes |
| Decided against a real consumer | No | No | Yes |
| What peers do | Unknown; no peer records writes | Same | Same |

**Recommendation:** C. Once D1 deferred the seam to #1347, nothing in this PR exercises the guard. It breaks only when #1347 makes the double an `Api` subclass, so it should change in that PR, against that double. Under A, any `Api`-subclass double that forgets the override crashes at its first write. B's recorder-absent guard would have `begin_write` guess at the recorder's wiring and could hide a production misconfiguration.
**Pick A instead if** you want #1347 to inherit a decided rule and accept a two-line change outside the write path now. **Pick B instead if** you expect several `Api`-subclass doubles and want a forgotten override to fail soft.
**Reversibility:** easy.
**Ratified:** Chose C, leaving the guard unchanged and settling it in #1347's sketch against the real `FakeApi(Api)`, over removing it now with a no-op on `RecordingApi` (A) or also softening `begin_write` (B), so this PR stays scoped to writes and the guard changes in the PR that breaks it, accepting that #1347 must restate it; A and the 2026-12-14 probe result go into #1347's notes. Chosen by the user in sketch challenge Finding 11, replacing the earlier ratification of A.

### D5: Is the send helper a method on `Api` or a function in `api/writes.py`?

**Situation:** The two mixins (`ApiServiceCallsMixin`, `ApiEntityDataMixin`) reach `Api` methods through `TYPE_CHECKING` host stubs, marked with `dup-ignore` comments (`src/hassette/api/service_calls.py:64-88`, `src/hassette/api/entity_data.py:45-80`). `HelperClient` holds `self._api` and calls it directly, so it needs no stub. A send helper on `Api` would need one more stub per mixin, and each mixin's `begin_write` stub goes away, since `begin_write` is then called only from `send_write`. `ApiServiceCallsMixin`'s `ws_send_and_wait` and `ws_send_json` stubs go too, since only its writes used them. `ApiEntityDataMixin`'s `rest_request`/`post_rest_request` stubs stay for its reads. Once D1 deferred the seam, the helper overrides nothing. Raised by sketch challenge Finding 12.

**Deciding factor:** the send helper sits where every host already reaches `Api`'s send machinery, and where #1347's override seam will live.

**Options:**
- **A:** A method on `Api`, with a host stub in each of the two mixins, the same way the transports are reached today.
- **B:** A module-level function in `api/writes.py` that takes the `Api`. Each host imports one name. Once `begin_write` is called only from the helper, the hosts' `begin_write` stubs go too.

| | A | B |
|---|---|---|
| Signature restated per host | Yes (two stub copies) | No |
| Matches how transports are reached today | Yes | No |
| Fits the house "functions over methods" rule | No | Yes |
| `Api` class grows | Yes | No |
| What peers do | botocore, Stripe, NetDaemon: method on the client | None found as a free function |

**Recommendation:** A. Every hassette write host already reaches the transports through `Api` methods, and the peers put their send primitive on the client too. #1347 is likely to add an overridable transport-call method on `Api` beside it, so the helper should sit where that seam will live. The extra host stubs follow the existing `dup-ignore` pattern.
**Pick B instead if** you'd rather avoid the two stub copies and follow the house "functions over methods" rule.
**Reversibility:** easy.
**Ratified:** Chose A, a send-helper method on `Api` with a host stub per write host, over a module-level function in `api/writes.py` (B), so the helper matches how every host reaches the transports today and sits on the class where #1347's override seam will live, accepting two mixin stub copies of its signature under `dup-ignore`. Chosen by the user in sketch challenge Finding 12, reversing their first answer of B.

## Assumed

- **Sugar lowers before the send step.** `turn_on`/`turn_off`/`toggle`, `notify` and the counter helpers reach `call_service`, so only the seven write bodies build descriptions. Evidence: `api/service_calls.py` `_entity_service` and `notify`; `api/helpers.py` `_counter_action`.
- **A sent WebSocket write's row belongs to its pending-reply entry.** The caller records only `not_sent`, and a timeout or cancellation writes nothing from the caller. Evidence: `design/specs/149-api-write-records/design.md` D1; `core/websocket_io.py` `send_and_wait`/`send_fire_and_forget` (`on_resolve`).
- **The REST outcome mapping is fixed:** connect failure → `not_sent`, HTTP error → `rejected` with the status as `error_code`, anything after send → `connection_lost`. Evidence: spec 149 (`not_sent` decision, REST paragraph); `ApiWriteHandle.resolve_rest_failure`.
- **A record keeps its first outcome.** Evidence: `ApiWriteHandle.resolve` (`resolved` flag).
- **`begin_write` must run before the request is registered or sent**, so the insert is queued ahead of the update. Evidence: `core/api_write_recorder.py` module docstring.
- **Recorded `target` and `data` come from the caller's payload, never the unwrapped wire copy.** Evidence: spec 149 Assumed (SecretStr); `service_calls.py` comment above `begin_write`.
- **Writes are sent once.** Every write passes `retry_on_timeout=False`, and `send_and_wait` refuses `on_resolve` with retries. Evidence: `core/websocket_io.py` `send_and_wait` ValueError.
- **An unrecorded fire-and-forget write isn't reply-tracked** (`send_json`). So today the framework's own `Api` never logs the rejected fire-and-forget WARNING, and the posture keeps that. Evidence: `api/api.py` `ws_send_json`.
- **`ApiSyncFacade` is generated from `Api`'s public async methods**, including the internal transports, because `is_wrappable()` ignores `INTERNAL_METHODS`. So it gains a regenerated `send_write` wrapper (Summary). Evidence: `api/sync.py:58-101`; `codegen/src/hassette_codegen/sync_facade/ast_utils.py:289-302, 320`.
- **The generated `testing/_sync_facade.py` stubs `ws_send_json`/`ws_send_and_wait`** with `record=` signatures. They're generated from `RecordingApi`, which this PR leaves alone, so a transport signature change affects them only if regeneration is triggered. Evidence: `src/hassette/testing/_sync_facade.py:115-121`.
- **An `Api` subclass constructs and runs under `AppTestHarness`** (`FinalMeta`, real `HelperClient` and `ApiSyncFacade`). Evidence: the 2026-12-14 probe (`AppTestHarness` with the injected double swapped for an `Api` subclass overriding the transports).

## Build

- [x] Implementation and tests committed
- [x] Docs: `testing/factories.md` lists `send_write()` among `RecordingApi`'s `NotImplementedError` methods; no user-facing behavior changed
- [x] Ship-time challenge

**Calls made during the build:**
- `_ws_helper_call` is gone (ship-time challenge Finding 8): its only caller was the helper list read, now inlined in `helpers.fetch_stored_items`, so `api.py`'s late import is back to `HelperClient` alone.
- `set_state`'s pre-read is slated to go (#4814, merge from the state cache), after which `prepare` serves helper `update` alone.
- `WireRequest` is a union of two frozen types, `WsRequest(payload)` and `RestRequest(method, path, body, parse_json)`, each with its unwrapped payload or body out of `repr`: a single class with optional fields would let a write carry both shapes, and the union lets `send_write` narrow on the type.
- `on_rejected` takes the `WsRequest`, not any `WireRequest`: only a WebSocket write raises `CommandRejectedError`, so the helper rewrap reads `payload` without a type check.
- The REST arm sends through `rest_request(method, path, data=body)` for both REST writes, replacing `set_state`'s `post_rest_request` call (which forwards to the same `rest_request`). Unit tests now mock REST at `rest_request` with a method-keyed fake (`rest_by_method` in `tests/unit/conftest.py`), switched before the move so the pins ran against both versions.
- `send_write` raises `TypeError`, before anything is recorded, when a write has neither a request nor a `prepare`. Every in-repo write has one, so this only catches a mistake in a future write.
- `ApiProtocol` and `RecordingApi` gain a `send_write` declaration and `not_implemented` stub, as `ws_send_*` have. `test_recording_api_protocol_parity.py` requires every public async `Api` method on the protocol; the stub raises the same `NotImplementedError` the double's `__getattr__` already raised, so the double's behavior doesn't change.
- Helper write payloads put `type` last (`{**fields, "type": ...}`), so a field can't replace the command; before, a `type` field raised a duplicate-keyword `TypeError`. No helper params model or stored item has one.
- The sync-facade codegen header (`codegen/src/hassette_codegen/sync_facade/generic.py`) imports `Awaitable`, `Callable`, `ApiWrite`, `WireRequest`, `WsRequest` and `CommandRejectedError` at runtime, since the generated signature's annotations are evaluated.

## Addendum

### 2026-12-14: `RecordingApi` drops its transport stubs to stay under the file-size gate

The pre-push file-size gate (`tools/check_file_size_regressions.py`) blocked `src/hassette/testing/recording_api.py` growing past its oversized baseline. `RecordingApi`'s `ws_send_and_wait`, `ws_send_json` and `send_write` stubs are gone: its `__getattr__` already raises the same `not_implemented` error for any public name it lacks, so the double behaves as before and `testing/factories.md` stays accurate. `ApiProtocol` keeps `send_write` for the parity test, declared as `send_write(self, write: ApiWrite, **kwargs: Any)` in the style of its `ws_send_*` entries, rather than the full `prepare`/`on_rejected` signature the Build section describes.
