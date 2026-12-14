---
topic: "One send step for every Api write: typed description, transport choice, recording, outcome mapping"
date: 2026-12-14
status: Draft
---

# Prior Art: A Single Send Step for the Api Write Path

## The Problem

Each hassette `Api` write builds its own wire payload, its own telemetry description, picks its own transport, and resolves its own telemetry record on every failure path. The rules for what the caller sees (return, raise, or a WARNING for a rejected fire-and-forget write) are spread across the transports and the write recorder. A test double can only plug in at the public methods (and re-implement those rules) or at the untyped transports (and decode wire dicts). #4738 proposes one typed description per write plus one send step on `Api` that owns recording, transport choice and the outcome mapping, so a `FakeApi(Api)` can later override only "what Home Assistant did". This survey asks how peer client libraries structure that path, where they put the outcome mapping, how they handle writes that must read first, and where their test doubles plug in.

Companion briefs: `design/research/2026-12-11-test-double-call-vocabulary/prior-art.md` (what a record describes) and `design/research/2026-12-04-test-api-double/research.md` (the double's shape). Source of the issue: `design/audits/2026-12-11-testing-milestone-seams/api.md` (SEAM-1).

## How We Do It Today

- Seven hand-written write sites: `_call_service` and `_fire_event` (`api/service_calls.py`), `_set_state` and `delete_entity` (`api/entity_data.py`), helper `create`/`update`/`delete` (`api/helpers.py`). Sugar (`turn_on`/`turn_off`/`toggle`, `notify`, counter actions) lowers to `call_service` before any of that.
- Each site calls `begin_write(kind, operation, target=, data=, fire_and_forget=)` (`api/api.py`), which returns `None` unless `App` called `record_writes_for`, then guards the handle on every path with `resolve_unsent` / `resolve_rest_failure` / `read_before_write` (`api/write_outcomes.py`) or `record.resolve("success")`.
- Transports: `ws_send_json` (fire-and-forget; with a record the reply is tracked in the background), `ws_send_and_wait` (raises `CommandRejectedError` / `OutcomeUnknownError`), `rest_request`. Who resolves the record is fixed per transport (spec 149 D1, D4): the WS pending-reply entry resolves sent WS writes; the REST caller resolves REST writes.
- A rejected fire-and-forget write becomes a WARNING inside `ApiWriteHandle.resolve` (`core/api_write_recorder.py`), so it only happens when the write is recorded.
- Two writes read first: `set_state` GETs current attributes and merges (HA's POST replaces the attribute set), and `HelperClient.update` reads `<domain>/list` and merges. A failed read resolves the already-begun record `not_sent`.
- The double (`testing/recording_api.py`) is a `Resource`, not an `Api`, and records raw per-method kwargs. A throwaway probe on 2026-12-14 showed an `Api` subclass constructs and runs under `AppTestHarness`, but `App.__init__` then calls `record_writes_for` and the first write fails because the harness doesn't wire `ApiWriteRecorder`.

## Patterns Found

### 1. Typed or typed-ish request, one send primitive, outcome mapping inside it (closest to the proposal)

**Used by:** botocore, stripe-python, NetDaemon (client layer), homeassistant-api (REST), AppDaemon (WS only, partial)

**How it works:** Public methods are thin: build parameters and name the operation. One internal function (`_make_api_call`, `_APIRequestor.request`, `HomeAssistantConnection.SendCommandAndReturnHassMessageResponseAsync`, `request()`) does the send, observes, and maps the response to a return value or an exception. botocore also emits `before-call`/`after-call`/`after-call-error` events from there, so recording is a subscriber, not inline code. Stripe puts retry and an idempotency key on every POST at the transport layer, so "outcome unknown" (network error mid-POST) is retried safely instead of surfaced.

**Strengths:** Recording and mapping each exist once. A new operation cannot forget them. Behavior of error classes is the same for every method.

**Weaknesses:** Operation-specific error context is thinner (botocore passes `operation_name` into the exception; NetDaemon's message embeds the serialised command, which is a workaround for losing method context). Stripe and botocore get away with it because their calls are uniform and generated; Hassette's mix of WS-send-no-wait, WS-await and REST is less uniform. botocore's dispatch function is ~100 lines; its size is the cost of owning everything.

**Example:** https://github.com/boto/botocore/blob/6fef750/botocore/client.py#L1005-L1113

**Read:** botocore: `botocore/client.py` L599-L612, L1005-L1135 (opened). stripe-python: `stripe/_api_requestor.py` L286-L322, `stripe/_stripe_service.py` L36-L55, `stripe/_customer_service.py` L327-L344 (opened). NetDaemon: `HomeAssistantConnection.cs` L109-L160, L200-L232 (opened). homeassistant-api: `asyncclient.py` L83-L110 (opened). AppDaemon: `hassplugin.py` L363-L440, L725-L822 (opened; WS only, REST goes through a different function).

### 2. Awaited vs fire-and-forget as two entry points on one send primitive, with log-only outcome for the latter

**Used by:** NetDaemon, HA core (server side), hass-client, zigpy, aioesphomeapi, AppDaemon (via `silent`/ad_status)

**How it works:** The delivery mode is a parameter or a sibling method on the same primitive, not a separate code path per write. NetDaemon: `SendCommandAsync` registers the pending result and hands it to `ResultMessageHandler`, which logs error/timeout/exception, while `SendCommandAndReturnResponseAsync` awaits and throws. `IHaContext.CallService` is additionally wrapped in `BackgroundTaskTracker` (logs at ERROR). HA core `ServiceRegistry.async_call(blocking=False)`: validation errors raise before scheduling; execution errors are logged by `_run_service_call_catch_exceptions` (Unauthorized as WARNING, other exceptions via `_LOGGER.exception`). hass-client: `send_command` vs `send_command_no_wait`. zigpy: `expect_reply=False` returns after send; `True` awaits a keyed future with timeout and retries. aioesphomeapi: `send_message` (no outcome exists) vs `send_message_await_response`.
**Strengths:** The log-vs-raise decision is in one place per delivery mode. NetDaemon's fire-and-forget logs rejected commands with the full serialised command.
**Weaknesses:** NetDaemon's fire-and-forget rejection log goes to ERROR; HA core's goes to ERROR via `exception()` (WARNING for Unauthorized); AppDaemon's goes to WARNING (L296). No peer has a distinct "outcome unknown" return: for zigpy and AppDaemon a timeout is the same code path as other failures (AppDaemon returns `{"success": False, "ad_status": "TIMEOUT"}`), for NetDaemon a timeout becomes a warning-level log in `ResultMessageHandler`, and for Stripe it is handled by retry plus idempotency key, not by telling the caller. Your three-way split (rejected / never sent / unknown) has no direct peer; only Stripe's `APIConnectionError` vs HTTP error distinction in `_should_retry` is close.
**Example:** https://github.com/net-daemon/netdaemon/blob/1a84450/src/Client/NetDaemon.HassClient/Internal/HomeAssistantConnection.cs#L109-L116 and `ResultMessageHandlerTests.cs`
**Read:** NetDaemon: `HomeAssistantConnection.cs`, `AppScopedHaContextProvider.cs` L72-L89, `BackgroundTaskTracker.cs`, `ResultMessageHandlerTests.cs` (opened). HA core: `core.py` L2998-L3095 (opened). hass-client: `client.py` L231-L255 (opened). zigpy: `device.py` L1323-L1440 (opened). aioesphomeapi: `connection.py` L1018-L1033, L1157-L1167 (opened). AppDaemon: `hassplugin.py` L277-L298, L363-L440 (opened).

### 3. Pipeline of policies with swappable transport

**Used by:** Azure SDK core, httpx (transport only), stripe-python (HTTP client), botocore (event handlers as the same idea)

**How it works:** Cross-cutting behavior (logging, request id, retry, auth) lives in an ordered chain of policies; the last node is the transport. The caller of the pipeline gets a response object and then does its own status interpretation. Azure generated code does this per operation: `pipeline.run(request)`, then `map_error(...)` with a per-operation `error_map`. In tests, replace the transport (`HttpTransport` in Azure, `MockTransport(handler)` in httpx, `stripe.default_http_client`).

**Strengths:** Strong separation: recording and delivery are shared, and mapping can differ per call without touching them. Doubles are tiny (a function from request to response).

**Weaknesses:** Mapping is duplicated. It is tolerable only because Azure generates the code. A hand-written library gets N copies of the status-to-exception block, which is the problem the proposal wants to remove. Policy chains are heavy for a library with one transport and a handful of writes. `[no source found]` for any documented complaint, but the generated-code reliance is visible in the source itself.

**Example:** https://github.com/Azure/azure-sdk-for-python/blob/e5fb63b4/sdk/core/azure-core/azure/core/pipeline/_base.py#L230-L242 and `_operations.py` (map_error block)

**Read:** Azure: `pipeline/_base.py` L106-L131, L167-L178, L230-L242, `exceptions.py` L152-L163, `azure-mgmt-app/.../_operations.py` (opened). httpx: `_transports/mock.py` L15-L45, `_client.py` L1001-L1030 (opened). stripe: `tests/conftest.py` L88-L96 (opened).

### 4. Test double hooks mid-dispatch and reuses production's outcome mapping

**Used by:** botocore Stubber, stripe-python (`HTTPClientMock`), httpx `MockTransport`, NetDaemon tests (typed-command assert)

**How it works:** The fake overrides the step that stands for "what the server did" and nothing above or below it. Stubber's `before-call` handler returns `(http_response, parsed)`; botocore's real code then maps status to an exception, so `add_client_error` tests the real error classes. Stripe's `http_client_mock` returns `(body, status, headers)`; `_interpret_response` runs as in production. NetDaemon tests assert on the typed `CallServiceCommand` passed to a mocked `SendCommandAsync`, so the double is at the command boundary but the outcome mapping is not exercised (separate handler tests cover it). zigpy and aioesphomeapi tests patch one level down (`app.request`, `connection.send_message`) and assert the typed request, with no outcome mapping.

**Strengths:** One override point. Public methods don't each need re-implementing. When the double sits below the mapping, it cannot disagree with production about what a rejection looks like.

**Weaknesses:** Stubber needs a strict ordered queue and must validate params to be useful, which is a lot of code (`_assert_expected_call_order`, `_assert_expected_params`). A double that sits above the mapping (NetDaemon, zigpy, aioesphomeapi) tests the command shape but not the outcome handling, so those need separate tests.

**Example:** https://github.com/boto/botocore/blob/6fef750/botocore/stub.py#L189-L215 and L387-L390

**Read:** botocore `stub.py` L189-L270, L387 (opened). stripe `tests/conftest.py` L88-L96 and `tests/http_client_mock.py` (function list only; the fixture file was opened, the mock's body was not). httpx `mock.py` (opened). NetDaemon `AppScopedHaContextProviderTest.cs` L27-L50 (opened). zigpy `tests/test_device.py` L1581, L1657 (grep hits only, surrounding tests not read). aioesphomeapi `tests/test_client.py` L306-L308, L948-L954 (opened).

### 5. Read-modify-write stays in the method (no peer folds it into dispatch)

**Used by:** pyscript (`state.set`), homeassistant-api (caller supplies full `State`), AppDaemon (`set_plugin_state` does not merge at all)

**How it works:** pyscript reads `hass.states.get`, copies attributes, merges kwargs, then `async_set`, inside the one method (in-process, so no race). homeassistant-api's `set_state(state)` takes the full model; if you want a merge, you read first yourself. AppDaemon's `set_plugin_state` POSTs whatever `attributes` it is given.

**Strengths:** Dispatch stays simple and uniform. The dispatch step never needs to do I/O before sending.

**Weaknesses:** The method that merges has its own error paths (read fails, then write) that dispatch can't see, so a read failure's outcome is not mapped by the shared step. No peer solves this over a network with a stale-read race; pyscript avoids it by being in process.

**Example:** https://github.com/custom-components/pyscript/blob/a3a3ca5/custom_components/pyscript/state.py#L290-L338

**Read:** pyscript `state.py` L290-L338 (opened). homeassistant-api `asyncclient.py` L348-L363 (opened). AppDaemon `hassplugin.py` L883-L905 (opened). No peer found doing "read, merge, then dispatch" inside the dispatch step. [no source found] for a library that treats it as a pre-step object (e.g. a `prepare()` that returns the final description).

### 6. Each method talks to the transport directly (no shared outcome step)

**Used by:** aioesphomeapi (`*_command`), hass-client (`call_service` -> `send_command`), AppDaemon (REST `set_plugin_state` vs WS `call_plugin_service`), homeassistant-api (WS classes duplicate REST methods)

**How it works:** Each public method builds its message and calls a send function. The send function exists (one primitive) but it only handles transport mechanics (ids, futures, timeouts). What the caller sees on failure is whatever that primitive produces; per-method wrappers add nothing. aioesphomeapi has ~20 `*_command` methods each constructing a protobuf and calling `send_message`. Its tests assert on the exact message sent.

**Strengths:** Trivial to read. The test per method is a one-liner assertion on the message. Right when there is no outcome to map (aioesphomeapi) or when callers want the raw result (hass-client returns the HA result dict).

**Weaknesses:** Recording and outcome handling are whatever the primitive does, so adding telemetry means editing the primitive (fine) but per-method differences (AppDaemon: WS path logs a WARNING, REST path logs an error and returns `None`) drift. AppDaemon shows the drift: two write paths with different failure conventions. These projects have no telemetry or hook requirement, which is why they get away with it.

**Example:** https://github.com/esphome/aioesphomeapi/blob/102a754/aioesphomeapi/client.py#L2077-L2080

**Read:** aioesphomeapi `client.py` L2077-L2080, `connection.py`, `tests/test_client.py` (opened). hass-client `client.py` L177-L255 (opened). AppDaemon `hassplugin.py` L725-L905 (opened). homeassistant-api (opened: `asyncclient.py`; sync/WS classes seen only by `grep` of method names).

## Anti-Patterns

- **Mapping duplicated per operation** (Azure generated clients, `map_error` block in every operation). Fine when generated; a maintenance cost when hand-written. Source: `_operations.py` in azure-mgmt-app.
- **Divergent failure conventions across paths** (AppDaemon: WS write returns `{"success": False,...}` plus WARNING; REST write returns `None` plus ERROR log). Source: `hassplugin.py` L296 vs L902-L905.
- **Error context recovered by serialising the whole command into the message** (NetDaemon: `"Failed command ({command.Type}) error: ... Sent command is {command.ToJsonElement()}"`). This is the dispatch-step answer to "worse per-method error context," and it works only because the command is a single object. Source: `HomeAssistantConnection.cs` L136-L141.

## Emerging Trends

- Retry-safety by construction for writes: Stripe attaches an `Idempotency-Key` to every POST in the requestor (`_api_requestor.py` L712), so "never sent" vs "outcome unknown" is resolved by retrying, not by the caller. HA's REST/WS write calls carry no such key, so this does not transfer directly. [no source found] for an HA client doing it.

## Gaps

- **Documented downsides of single dispatch:** no maintainer write-up or issue complaining about the pattern's indirection or typing loss was found. I looked at the code only (botocore's dispatch function is long; NetDaemon's message embeds the command to compensate). Treat "downsides" above as inferred from code, not from project documentation.
- **pyscript's service-call path** (`custom_components/pyscript/function.py` `service_call`) not opened; only `state.set` was.
- **Stripe `tests/http_client_mock.py` body** and **zigpy test bodies** around `AsyncMock` not read in full.
- **HA core `hass.states.async_set` and `async_fire`** (fire-and-forget by nature, in process) not examined.
- **Azure `RetryPolicy` and `HttpLoggingPolicy` internals** not read; only the chain wiring and `_TransportRunner`.
- **hass-client SHA** not recorded.

## Relevance to Us

- **The proposal matches the most common shape among peers that have a uniform write path** (Pattern 1): botocore's `_make_api_call`, Stripe's `_APIRequestor.request`, NetDaemon's `SendCommandAsyncInternal` and homeassistant-api's `request()` each give public methods one send primitive that owns observation and outcome mapping. Hassette's seven hand-resolved sites look like the drift those peers avoid. AppDaemon, which keeps separate WS and REST write paths, shows the failure: the two paths already disagree on what a failure looks like (Pattern 6, Anti-Patterns).
- **Delivery mode as a parameter of one primitive is standard** (Pattern 2). NetDaemon, HA core (`blocking=False`), zigpy (`expect_reply`) and hass-client all keep awaited and fire-and-forget on one primitive, with fire-and-forget rejections logged rather than raised. Hassette already has the rule (WARNING for a rejected fire-and-forget write); the proposal only moves it to one place. Hassette's three-way failure split (rejected / not sent / outcome unknown) has no direct peer, so the mapping table is hassette's own and should stay as-is, not be simplified toward a peer.
- **Where the fake plugs in decides whether it can disagree with production** (Pattern 4). Doubles that sit *below* the outcome mapping (botocore Stubber, Stripe's HTTP client mock, httpx `MockTransport`) get production's error classes for free. Doubles that sit *above* it (NetDaemon, zigpy, aioesphomeapi) only check the command and need separate tests for outcome handling. This supports the proposal's split: the send step owns the mapping, and the fake overrides only "what HA did" underneath it. It argues against putting the outcome mapping in an overridable method the fake replaces.
- **No peer folds read-modify-write into the dispatch step** (Pattern 5). pyscript merges inside the method, homeassistant-api makes the caller pass a full `State`, AppDaemon doesn't merge. So `set_state` and helper `update` should keep their read in the method and hand the send step a finished description. The one hassette-specific wrinkle: today the telemetry record begins *before* the read, so a failed read still leaves a `not_sent` row. If the send step owns `begin_write`, a read that fails before the send step is called leaves no row unless the design keeps a way to record it. No peer records writes this way, so this is hassette's own call.
- **Recording as a hook subscriber (botocore events, Azure policies) is more machinery than hassette needs.** Those exist because the libraries serve many independent observers. Hassette has one recorder; a direct call from the send step is enough. Event hooks or a policy chain would be building beyond peers of hassette's size.
- **Error context:** single dispatch thins per-method context; NetDaemon compensates by putting the whole serialised command in the error message. Hassette's helper path already rewraps `CommandRejectedError` with domain context (`_ws_helper_call`), and per-method reply parsing (`ServiceResponse`, helper record validation, `delete_entity`'s 204 check) is per-method in every peer too. Those can stay in the methods.

## Recommendation

Go ahead with #4738's shape; prior art doesn't change it, and it sharpens three points for the sketch:

1. **Keep the outcome mapping inside the send step, below which the fake overrides only the transport answer** (Pattern 4: Stubber, Stripe, httpx). Don't make the mapping itself the override point.
2. **Leave read-before-write in `set_state` and helper `update`** (Pattern 5: no peer puts it in dispatch). The sketch has to decide how those two keep their `not_sent` row when the read fails, given the send step owns `begin_write`. That is a hassette-only question.
3. **Call the recorder directly from the send step; don't add an event/hook or policy layer** (botocore and Azure carry that for many observers; hassette has one).

Keep per-method reply parsing and the helper error rewrap in the methods, as every peer does. Keep the three-way failure split; no peer simplifies it in a way that fits HA's non-idempotent writes (Stripe's idempotency-key retry doesn't transfer, since HA's API has no such key).

Gaps: no maintainer write-up of single-dispatch downsides was found, so the downsides above are inferred from code. pyscript's service-call path, Stripe's mock body and zigpy's test bodies weren't read in full. None of the three points above rests on those.

## Sources

### Reference implementations

1. **botocore `BaseClient._make_api_call`** — https://github.com/boto/botocore/blob/6fef750/botocore/client.py#L1005-L1113 (code). **Opened: yes.** Every generated method (`_api_call`, L599-612) forwards `(operation_name, kwargs)` to one function. That function records (`history_recorder`), builds the request dict, emits `before-call` / `after-call` / `after-call-error` events, calls the endpoint, then maps `status_code >= 300` to a typed exception (L1103-1113). Relevance: closest match to the proposal (one dispatch, recording and outcome mapping in one place).
2. **botocore `Stubber`** — https://github.com/boto/botocore/blob/6fef750/botocore/stub.py#L189-L215, L250-L270, L387 (code). **Opened: yes.** Registers `before-call.*.*` and `before-parameter-build.*.*` handlers. The `before-call` handler returns a canned `(AWSResponse(None, 200,...), parsed)` tuple. `add_client_error` queues a 400 response carrying an `Error` dict. The real mapping at L1103-1113 then turns that into the real exception class. Relevance: a test double that hooks mid-dispatch and reuses production's outcome mapping.
3. **stripe-python `_APIRequestor.request` + `_StripeService._request`** — https://github.com/stripe/stripe-python/blob/ea6ebd2/stripe/_api_requestor.py#L286-L322 and `stripe/_stripe_service.py#L36-L55` (code). **Opened: yes.** Service methods (e.g. `CustomerService.create`, `_customer_service.py#L327-L344`) are one-liners: `self._request("post", "/v1/customers", base_address="api", params=..., options=...)`. `request()` runs `request_raw` (transport, headers, idempotency key), then `_interpret_response` (error mapping), then converts to a typed object.
4. **stripe-python retry/idempotency/test double** — `stripe/_http_client.py#L120-L165` (`_should_retry`), `stripe/_api_requestor.py#L707-L713` (auto `Idempotency-Key` on every POST), `tests/conftest.py#L88-L96` (`http_client_mock` swaps `stripe.default_http_client`). **Opened: yes.** Retry decisions use "network error" vs "5xx" vs a `stripe-should-retry` header. A POST is retry-safe because of the key. The test fake replaces the HTTP client one layer below the requestor, so `_interpret_response` is still the production code.
5. **Azure core `Pipeline`** — https://github.com/Azure/azure-sdk-for-python/blob/e5fb63b4/sdk/core/azure-core/azure/core/pipeline/_base.py#L106-L131, L167-L178, L230-L242 (code). **Opened: yes.** Policies are chained; the last node is `_TransportRunner`, which calls `self._sender.send(...)`. Logging, retry, and request-id live in policies (`policies/_universal.py`: `HttpLoggingPolicy`, `RequestIdPolicy`, ...). Swapping the `HttpTransport` is the test seam.
6. **Azure generated operations and `map_error`** — `azure/core/exceptions.py#L152-L163` and a generated client, `sdk/app/azure-mgmt-app/azure/mgmt/app/operations/_operations.py` around L100-L130 (code). **Opened: yes.** Each generated operation builds its request with a `build_*_request` function, calls `self._client._pipeline.run(request, ...)`, then checks `response.status_code not in [200]`, calls `map_error(...)` and raises `HttpResponseError`. So the pipeline owns delivery and observation, but outcome mapping is repeated in every operation (it is generated code).
7. **NetDaemon `HomeAssistantConnection`** — https://github.com/net-daemon/netdaemon/blob/1a84450/src/Client/NetDaemon.HassClient/Internal/HomeAssistantConnection.cs#L109-L160, L200-L232 (code). **Opened: yes.** Typed `CommandMessage` subclasses (e.g. `CallServiceCommand`). One `SendCommandAsyncInternal` assigns the id, registers a pending-result future, and sends through `_transportPipeline`. Three public wrappers sit on it: `SendCommandAsync` (hands the result task to `ResultMessageHandler.HandleResult`, which only logs), `SendCommandAndReturnHassMessageResponseAsync` (awaits and throws `InvalidOperationException` when `Success` is false), and `...ResponseAsync<T,TResult>` (deserialises).
8. **NetDaemon `AppScopedHaContextProvider` and tests** — `src/HassModel/NetDaemon.HassModel/Internal/AppScopedHaContextProvider.cs#L72-L89`, `BackgroundTaskTracker.cs#L5-L40`, `src/Client/NetDaemon.HassClient.Tests/HelperTest/ResultMessageHandlerTests.cs`, `src/HassModel/NetDaemon.HassModel.Tests/Internal/AppScopedHaContextProviderTest.cs#L27-L50`. **Opened: yes.** `IHaContext.CallService` is fire-and-forget: it hands `connection.CallServiceAsync(...)` to `BackgroundTaskTracker`, which logs any exception at ERROR. `CallServiceWithResponseAsync` awaits and propagates. Tests mock `IHomeAssistantConnection` and assert `SendCommandAsync<CallServiceCommand>(expectedCommand, ...)` was called with a typed command, so the test seam is the typed command at the connection boundary. A separate test class pins that `ResultMessageHandler` logs rather than throws.
9. **AppDaemon hass plugin** — https://github.com/AppDaemon/appdaemon/blob/49c7027/appdaemon/plugins/hass/hassplugin.py#L363-L440 (`websocket_send_json`), L194-L300 (`receive_result`), L725-L822 (`call_plugin_service`), L883-L905 (`set_plugin_state`). **Opened: yes.** `call_plugin_service` builds the `call_service` dict inline and hands it to `websocket_send_json`, which assigns an id, awaits a future, and turns timeout/cancel into `{"success": False, "ad_status": "TIMEOUT"}` plus a WARNING. `receive_result` logs `success: False` as WARNING (unless `silent`). So callers get a result dict, not an exception, on rejection. `set_plugin_state` POSTs `state` and `attributes` to REST directly, with no read-merge. `set_plugin_state` and `call_plugin_service` are separate code paths (REST via `http_method`, WS via `websocket_send_json`).
10. **HA core `handle_call_service` and `ServiceRegistry.async_call`** — `homeassistant/components/websocket_api/commands.py#L321-L400`, `homeassistant/core.py#L2960-L3095` (code, `dev` ed7efbc7). **Opened: yes.** Server side. A `@websocket_command({...schema...})` decorator pairs a typed schema with a handler; one `try/except` maps `ServiceNotFound`, `Invalid`, `ServiceValidationError`, `HomeAssistantError` to distinct error codes. With `blocking=False`, `async_call` returns `None` as soon as the call is scheduled; errors from execution go to `_run_service_call_catch_exceptions`, which logs them. Validation errors (unknown service, bad `return_response`) are raised before scheduling. Relevance: HA itself has the same awaited/fire-and-forget split in one function.
11. **hass-client (music-assistant)** — `hass_client/client.py#L177-L201, L231-L255`. **Opened: yes.** `call_service` builds `params` and calls `self.send_command("call_service", **params)`. `send_command` registers a future and awaits it; `send_command_no_wait` just sends. So there is one thin send primitive in two modes, with a dict instead of a typed command. No outcome mapping beyond what the future holds. Has no `set_state`.
12. **homeassistant-api (GrandMoff100)** — `homeassistant_api/asyncclient.py#L83-L110, L348-L363`, `processing.py#L131-L140`. **Opened: yes.** One `request()` method does URL, timeout-to-`RequestTimeoutError`, and `process_response` (status check, then parse). `set_state(state: State)` takes a complete `State` model and POSTs it; the caller does any merge. WS variants of each method are separate classes with their own copies.
13. **aioesphomeapi** — `aioesphomeapi/client.py#L2077-L2080` (`switch_command`), `connection.py#L1018-L1033, L1157-L1167`; tests `tests/test_client.py#L306-L308, L948-L954`. **Opened: yes.** Each `*_command` method builds a typed protobuf (`SwitchCommandRequest(...)`) and calls `self._get_connection().send_message(...)`, returning `None`. There is no outcome (the device sends no reply for these). Awaited calls use `send_message_await_response` with a timeout. The test double is `client._connection.send_message = MagicMock()` and the test asserts `send.assert_called_once_with(SwitchCommandRequest(**req))`.
14. **zigpy `Device.request`** — https://github.com/zigpy/zigpy/blob/5796880/zigpy/device.py#L1323-L1440 and `zigpy/zcl/__init__.py#L809-L849`. **Opened: yes.** `Cluster.request` builds a header and typed command (`_create_request`), serialises, and calls `Device.request`. That one function takes `expect_reply` (False returns `None` right after send; True registers a response future keyed by `ResponseKey`, awaits it under a timeout), retries with `retries`/`retry_delay`, and takes concurrency slots. Tests replace `dev._application.request = AsyncMock(...)` (`tests/test_device.py#L1581, L1657`).
15. **httpx `MockTransport`** — `httpx/_transports/mock.py#L15-L45`, `_client.py#L1001-L1030`. **Opened: yes.** The client calls `transport.handle_request(request)` and then runs its own post-processing (cookies, logging, redirects, `raise_for_status` left to caller). `MockTransport(handler)` swaps only the transport with a `Request -> Response` function. Relevance: the idiom "the fake answers what the server did and production does the rest."
16. **pyscript `state.set`** — `custom_components/pyscript/state.py#L290-L338`. **Opened: yes.** Runs inside HA. Reads current state, copies attributes, merges kwargs, then `hass.states.async_set`. Read-modify-write is in the method itself, with no dispatch layer (there is none; it is an in-process call).
