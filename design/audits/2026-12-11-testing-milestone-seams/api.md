# Seam audit: `Api` (src/hassette/api/) and its test double

## 1. Verdict

**SEAM (narrow, write path only), confidence about 65%.** Settle it before building #1349 and #1351. #1347, #1348, #1352 and #1353 can go ahead on `FakeApi(Api)` without production rework.

## 2. Seams found

### SEAM-1: production works out what a write *is* and how it *ends*, but only inside each method body

**The flaw.** Each named write builds two facts inline and hands neither to anything a fake could replace:

1. **What the write is.** The canonical form is kind, operation, normalized target and data. `_call_service` drops `None` values from the data (`service_calls.py:241`), merges `target` keys passed as data the way Home Assistant does (`service_call_target`/`service_call_data`, `service_calls.py:249-255`, `write_targets.py:15-51`), and records `turn_on`/`turn_off`/`toggle`/`notify`/counter actions as `call_service` (`service_calls.py:322-332, 360-361`; `helpers.py:380-391`; stated as the contract in `wire/src/hassette_wire/literals.py:96-100`).
2. **How it ends.** The delivery mode is `fire_and_forget = not (return_response or wait_for_ack)` (`service_calls.py:254`). That mode decides what the caller sees: a fire-and-forget write can only raise `CommandNotSentError` (`api.py:362-384`). A rejection of one becomes a WARNING through `ApiWriteHandle.resolve` → `warn_rejected` (`core/api_write_recorder.py:88-132`), not an exception. Waited writes raise `CommandRejectedError` or `OutcomeUnknownError` (`api.py:322-360`).

The canonical form only leaves the method as a telemetry side effect: `begin_write(...)`, which returns `None` unless `record_writes_for` ran (`api.py:288-320`). Every write method resolves its record by hand (`write_outcomes.py:52-58`: "every write method guards its handle"; the hand-written sites are at `entity_data.py:354-385, 473-482`, `helpers.py:255, 308-313, 352`, `service_calls.py:131, 249`). That is the same shape #4648 named for failures: each site orders and guards its own report.

That leaves the double two places to plug in, and both make it mirror production:

- **At the public method** (today's `RecordingApi`, and the research brief's `FakeApi(Api)` that overrides every method). Here the double rebuilds its own record. It already differs from production (probe run on main):
  - `call_service("light", "turn_on", entity_id="light.x", brightness=None)` records `{'target': None, 'entity_id': 'light.x', 'brightness': None, ...}`. Production records `target={'entity_id': ['light.x']}`, `data=None`.
  - `turn_on("light.x")` records `method="turn_on"`. Production records `call_service` / `light.turn_on`.
  - So "was light.x turned on?" has two answers in the double and one in production. hautomate's tests already guess between `turn_off(entity_id=...)` and `call_service(..., target={...})` (`hautomate/tests/test_bedtime.py:1361-1371, 1695-1698`). They do it on `AsyncMock`s, but the guessing is the same.
- **At the transport** (`ws_send_and_wait`/`ws_send_json`/`rest_request`, all untyped `**data`). Here the double has to decode wire dicts (`{"type": "call_service", ...}`, REST URLs) to work out what was meant. That is reconstruction.

**Issues it forces into workarounds.**

- **#1349.** "One documented meaning" and "one central record-construction helper" would produce a third record shape that only the double uses, next to the call arguments and `api_writes`. "Hautomate no longer needs to guess" fails as long as `turn_on` and `call_service` record under different names with differently normalized targets. The issue's own re-review already asks whether `ApiCall` should carry the outcome #4002 records. Production owns that model too (`ApiWriteOutcome`, `literals.py:104-109`).
- **#1351.** A configured exception has to be correct for the write's delivery mode. Otherwise a test can make fire-and-forget `call_service` raise `CommandRejectedError`, which production never does. The research brief's open question ("should the fake refuse a configured `CommandRejectedError` there?") is exactly the double having to restate a production rule. A rejected fire-and-forget write should produce a WARNING, and the double can only get that by copying `warn_rejected`'s behavior.

**Shape of the production fix.** Make a write's description (kind, operation, normalized target/data, delivery mode, payload) a value the named method builds and hands to one `Api` send step. That step should own `begin_write`, transport choice and outcome resolution. Also pull the mapping from what Home Assistant did (success, rejected, not sent, lost) to what the caller sees (return, raise, or WARN) into shared code. Then the double overrides only "what HA did": `ApiCall` becomes that description, and configured outcomes are mapped by production's own rule.

A smaller version is also possible: extract just the normalization and the delivery-mode/outcome mapping as functions the double calls. `service_call_target`/`service_call_data` are already public and reusable; the delivery rule and the rejection-to-WARNING rule are not.

**What isn't settled.** If the sketch decides the assertion vocabulary is deliberately "the method the app called" and not "the write Home Assistant received", the `turn_on` vs `call_service` split is a choice, not a flaw. The `None`-filtering, target-merge and delivery-mode mirrors remain either way.

### Not a seam, but a trap in the planned tooling: reads should inherit, not be overridden

Production reads already go through two primitives. `get_state`, `get_state_value`, `get_attribute`, `get_entity` and `get_state_or_none` all go through `get_state_raw`, and `get_states` goes through `get_states_raw` (`entity_data.py:83-204`, `api.py:462-492`). The one exception is `entity_exists`, which calls `rest_request` directly (`entity_data.py:96-111`).

The double re-implements every composed read, and it has already drifted:

- `RecordingApi.get_states` (`recording_api.py:717`) doesn't suppress `UnableToConvertStateError`. Production skips the state with a log line (`api.py:488`). So a seeded state that fails conversion raises in the double and is skipped in production.
- `get_attribute` (`recording_api.py:768`) converts from the seeded dict without the deep copy that `get_state_raw` does. That is the aliasing bug #1350 carries over from #1355.

The research brief's parity check #1 ("every public `Api` attribute is defined in `FakeApi.__dict__`") would lock this duplication in. The fix belongs in the tooling: override the read primitives and `entity_exists`, and make the transport methods fail closed so nothing falls through to real I/O. The composed reads then come from `Api` for free.

## 3. Issues that are fine as written

- **#1348 (async/sync core).** Production's `ApiSyncFacade` is a pure `task_bucket.run_sync(self._api.<m>(...))` adapter (`api/sync.py:84-591`), a clean seam. The body-copy generator exists only so a test body can call `.sync` on the loop thread, which production forbids on purpose (`task_bucket.py:305`, `utils/loop_guard.py:6`). Once the double is an `Api`, the production facade serves it as-is. Dropping in-loop `.sync` calls is a test-tooling decision, not a production flaw.
- **#1347 (name and shape).** This is test tooling. It needs one small production change in the same PR: `App.__init__` takes `api_factory: type[Resource]`, casts, and uses `isinstance(self.api, Api)` to mean "a double records nothing" (`app/app.py:166, 181-184`). With `FakeApi(Api)` that check flips to True and `record_writes_for` runs. The factory type and the "doubles record nothing" rule have to be restated (this disappears if SEAM-1's send step is what the double overrides).
- **#1352 (signature parity).** `ApiProtocol` (`recording_api.py:153-280`) is a hand copy of `Api` that exists only because the double doesn't inherit from it. Inheriting removes it, and no production change is needed. Drift checks can use `Api` as the source.
- **#1350 (helper storage).** The double reuses production's dispatch tables and `merge_update` (`recording_api.py:23-30, 58-88`). What is left to emulate is Home Assistant's behavior (id slugify, not-found, storage), not hassette's, which is legitimate fake work. `seed_helper` writing into the nested dict (`app_harness.py:524-539`) is a tooling problem with a tooling fix.
- **#1353 (clear vs reset).** Purely internal to the double (`recording_api.py:1074-1088`). It interacts with #1351 only through what `clear_calls` keeps.

## 4. Could not verify

- Whether `FakeApi(Api)` constructs cleanly under the harness. `Api.__init__` reads `hassette.api_service` and builds real `HelperClient`/`ApiSyncFacade` children (`api.py:270-277`). The harness substitutes an `AsyncMock` `_api_service` (`testing/_harness.py:437-440`). I did not check whether the harness hassette has a working `api_write_recorder` if `begin_write` runs under a double.
- How much of SEAM-1's fix the helper paths can share. `HelperClient.update` reads `<domain>/list` over the WebSocket before writing (`helpers.py:310`), so a single send seam still needs the double to answer that read. I didn't work out whether helpers should go through the send step or keep their own override point.
- Fidelity gap outside these issues: the double's `set_state` doesn't feed back into the seeded state. In production the change reaches `StateProxy` as a `state_changed` event. This was not part of the question, so I didn't pursue it.
