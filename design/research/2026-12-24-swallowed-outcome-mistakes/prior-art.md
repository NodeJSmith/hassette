---
topic: "Mistakes in a test's own configured outcome"
date: 2026-12-24
status: Draft
---

# Prior Art: Mistakes in a Test's Own Configured Outcome

## The Problem

A test tells a fake what a call should do, and gets that wrong: a function that can't take the call, or one that
returns a value the fake can't use. The error surfaces inside the code under test, where a broad `except` can swallow
it, and the test passes.

## How We Do It Today

`FakeApi.set_outcome` checks values and function signatures when the outcome is set. An unusable value returned by an
outcome function (`TypeError` only) and a request for response data nobody supplied are raised into the app and also
reported at the harness block's exit. An exception from the function's own body goes to the app unreported, which
`docs/pages/testing/harness.md` documents. An uncaught mistake is listed twice in `app_failures()` (KI-001 in spec 188).

## Patterns Found

### Pattern 1: Raise into the code under test and stop there
- **Used by**: unittest.mock, aioresponses, requests-mock, botocore Stubber, MSW (converted to a 500), nock (bad reply return), responses (callback errors), Moq strict.
- **How it works**: the error is an ordinary exception at the call site. `except Exception` can swallow it. The test must assert on calls or outcomes to notice.
  - unittest.mock: `side_effect(*args)` is called directly; a wrong-arity `TypeError` or an `AssertionError` propagates the same way as a deliberate raise. There is no config-time check of `side_effect`; the autospec check (`_check_signature`) is of the *mocked* callable's signature, at call time. Return values are not validated.
  - aioresponses: `__exit__` only calls `stop()`; `payload` is `json.dumps`ed at request time, so a cyclic payload raises `ValueError` into the code.
  - responses: unmatched raises `ConnectionError`; a callback exception is logged in `calls` and re-raised. A logged call is not a failure.
  - Moq: maintainer on a swallowed strict exception: "What needs to change is your test, not Moq's behaviour."
- **Strengths**: simple, no double reporting.
- **Weaknesses**: false pass under broad `except`; the complaint appears repeatedly (pytest-httpx #121, nock #884, MSW #946, moq #477).
- **Example**: https://github.com/devlooped/moq/issues/477
- **Read**: cpython `Lib/unittest/mock.py` (`_execute_mock_call`, `AsyncMockMixin`); aioresponses `core.py`; requests-mock `response.py`/`adapter.py`; botocore `stub.py`; msw `handle-request.ts`; nock `playback_interceptor.ts`; responses `__init__.py` (`_on_request`); moq `InterceptionAspects.cs`.

### Pattern 2: Record unmatched/unused expectations, check at teardown (not callback mistakes)
- **Used by**: pytest-httpx, responses (unused only), respx (uncalled only), botocore (opt-in `assert_no_pending_responses`).
- **How it works**:
  - pytest-httpx: no match, or a callback returning a non-`Response`, appends to `_requests_not_matched`, raises `httpx.TimeoutException` into the code, and fails at teardown (default since 0.31.0, `assert_all_requests_were_expected`). A callback that raises (deliberate, bug, or wrong arity) is not recorded; there is no `try` around `callback(request)` and no signature check. `add_response(json=...)` serializes at request time, so unserializable data raises into the code unrecorded.
  - respx: `AllMockedAssertionError` (unmatched) is raised and not recorded. `__exit__` runs only `assert_all_called`, and only if no exception is already propagating. Exceptions from a side effect (including arity `TypeError`) are wrapped in `SideEffectError`, then re-raised as the original, so a mistake and a deliberate raise are treated alike. A wrong sync return raises `TypeError` into the code, unrecorded. `inspect.getfullargspec` only looks for a `route` parameter.
  - responses: teardown checks only registrations never fired; a callback that raised counts as fired. `json=` is dumped at registration, so bad data fails in the test itself.
- **Strengths**: catches the most common swallowed case.
- **Weaknesses**: callback mistakes still pass silently; when the exception is *not* swallowed pytest-httpx reports both the failure and a teardown error (no dedup seen in code).
- **Example**: https://github.com/Colin-b/pytest_httpx/issues/121
- **Read**: `_httpx_mock.py`, `pytest_httpx/__init__.py`; respx `models.py`, `router.py`, `transports.py`; responses `__init__.py`; botocore `stub.py`.

Double reporting elsewhere: respx skips its check when an exception is already propagating; Mockito's `UniversalTestListener` skips the unused-stub report if the test already failed or a strict mismatch was already thrown.

### Pattern 3: Fail with something `except Exception` cannot catch
- **Used by**: gomock, httpx2-respx (fork of respx, fixture only, unmatched only).
- **How it works**: gomock calls `t.Fatalf` for unexpected calls, `Return` arity/type mistakes (at configuration), and `Do`/`DoAndReturn` arity mistakes (at call time; a `TODO` notes it should be checked earlier). Go's `Fatalf` marks the test failed and exits the goroutine, so `recover` can't undo it (Go language semantics, not verified in this research). httpx2-respx uses `pytest.fail`; `Failed` derives from `BaseException` (pytest `outcomes.py`).
- **Strengths**: no record/teardown machinery; no double report; covers the swallow case at the source.
- **Weaknesses**: changes what the code under test sees (its error path no longer runs); in asyncio, a `BaseException` raised in a background task behaves differently from one in the test body (not verified here).
- **Example**: https://github.com/Mergifyio/httpx2-respx/pull/87
- **Read**: uber-go/mock `call.go`, `controller.go`; secondary: httpx2-respx PR description; pytest `outcomes.py`.

### Pattern 4: Check what can be checked at configuration time
- **Used by**: Moq (callback parameter and return types), gomock (`Return`), Mockito (`validateFor` on the answer at stubbing), botocore (`validate_parameters` on the stubbed response), responses (`json=` dumped at `add`), requests-mock (argument types).
- **How it works**: the error lands in the test's own frame, where nothing can swallow it. In the Python libraries read, none checks a *callback's* signature at configuration time. Hassette's `signature.bind` check has no Python precedent found; the precedents are Moq (typed) and, for data, botocore.
- **Strengths**: best error location.
- **Weaknesses**: cannot cover what a function returns or does.
- **Example**: https://github.com/devlooped/moq/blob/v4.20.72/src/Moq/MethodCall.cs
- **Read**: the files named above.

Home Assistant (peer), for comparison: `async_mock_service(raise_exception=...)` raises the given exception; `AiohttpClientMocker` raises `AssertionError("No mock registered ...")` into the code and records nothing about it. Its teardown failures come from the loop exception handler (uncaught exceptions, re-raised after the test) and an autouse `fail_on_log_exception` that re-raises exceptions passed to HA's own `log_exception` helper. Neither sees an exception the code under test catches itself.

## Python 3.14 signature reading (Q7)

| Project | Choice |
|---|---|
| unittest.mock | `Format.FORWARDREF` (fixed 2026-03); still only catches `ValueError` |
| pytest | `Format.STRING` |
| FastAPI | `eval_str=True`, fallback `FORWARDREF` on `NameError` |
| pluggy | avoids `inspect.signature`; reads `__code__` |
| pytest-httpx, respx | no `inspect.signature` call (respx uses `getfullargspec`; its 3.14 behavior not checked) |

The proposed `STRING` patch matches pytest. Only parameter names and kinds are needed for `bind`, so nothing needs the annotations. No project found that skips the check when the read fails, apart from mock returning `None` on `ValueError`.

## Gaps

- No documented won't-fix about callback mistakes being swallowed turned up. The complaints found are about unmatched
  requests or strict-mock exceptions.
- NetDaemon and the Home Assistant frontend weren't read in detail.

## Relevance to Us

`FakeApi` is already stricter than the libraries read. The Python ones never check a callback's signature when it is
configured, and only pytest-httpx records an unusable return value for teardown. None records a wrong-arity callback or
a bug in its body. Reporting everything raised outside the function's body would be more machinery than any of them has.

The two holes under review are gaps in checks that already exist, and each closes without a new mechanism. pytest reads
signatures on Python 3.14 the way the proposed patch does. No library treats cyclic data specially: `json` raises its
own `ValueError`. Ours raises `RecursionError` because `unwrap_secrets` recurses before `json` sees the value.

## Recommendation

Keep the current design and close the two holes locally: read the signature with `Format.STRING` on Python 3.14, and
convert `ValueError` and `RecursionError` to the documented `TypeError` where response data is copied. Don't add a
general "anything outside the function is a mistake" rule. Keep the setup-time check, which puts the error on the
`set_outcome` line. Leave the double listing as it is: pytest-httpx reports twice too.

## Sources

All code permalinks are at the commit cloned on 2026-12-24.

| URL | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| https://github.com/python/cpython/blob/b29e39aa/Lib/unittest/mock.py | code | yes | signature bound at call time; `FORWARDREF` on 3.14+; nothing recorded | Q1, Q2, Q7 |
| https://github.com/python/cpython/issues/145754 , https://github.com/python/cpython/pull/145756 | issue/PR | yes (issue), PR via search text | autospec raised `NameError` on 3.14; fixed, merged 2026-03-20, backported (commit 7ba9580) | Q7 |
| https://github.com/pytest-dev/pytest/blob/083dabb1/src/_pytest/compat.py (issue #13549) | code | yes | `annotation_format=Format.STRING` on 3.14 | Q7 |
| https://github.com/fastapi/fastapi/blob/551b3d4a/fastapi/dependencies/utils.py | code | yes | tries `eval_str=True`, on `NameError` uses `FORWARDREF` | Q7 |
| https://github.com/pytest-dev/pluggy/blob/0484f3b0/src/pluggy/_decorators.py (`varnames`) | code | yes | reads `__code__`, never builds a Signature, so annotations are never evaluated | Q7 |
| https://github.com/Colin-b/pytest_httpx/blob/be48b5f6/pytest_httpx/_httpx_mock.py | code | yes | unmatched and bad-return recorded, asserted at teardown | Q2-4 |
| https://github.com/Colin-b/pytest_httpx/issues/121 | issue | yes | "swallowing exceptions" complaint; led to 0.31.0 teardown failure | Q5 |
| https://github.com/lundberg/respx/blob/57d8c297/respx/models.py , `router.py`, `transports.py` | code | yes | see Pattern 2 | Q1-4 |
| https://github.com/Mergifyio/httpx2-respx/pull/87 | PR (fork) | yes (description, not diff) | switched unmatched to `pytest.fail` because a client's `except Exception` hid it | Q2, Q5 |
| https://github.com/getsentry/responses/blob/4aa6ed21/responses/__init__.py | code | yes | see Pattern 2 | Q2-4, Q6 |
| https://github.com/pnuckowski/aioresponses/blob/f95f26bd/aioresponses/core.py | code | yes | no teardown check at all | Q2, Q3, Q6 |
| https://github.com/boto/botocore/blob/90ffd209/botocore/stub.py | code | yes | validates data at registration; call errors raised into code | Q1-3, Q6 |
| https://github.com/jamielennox/requests-mock/blob/9742d02a/requests_mock/response.py , `adapter.py` | code | yes | argument types checked at registration; callbacks run at request time; no teardown | Q1-3 |
| https://github.com/uber-go/mock/blob/d8c3a2a4/gomock/call.go , `controller.go` | code | yes | `Fatalf` for mistakes | Q1, Q2 |
| https://github.com/devlooped/moq/blob/v4.20.72/src/Moq/MethodCall.cs , `Interception/InterceptionAspects.cs` | code | yes | callback signature checked at setup; strict `MockException` thrown into code | Q1, Q2 |
| https://github.com/devlooped/moq/issues/477 (also #285) | issue | #477 yes, #285 snippet | swallowed strict exception; maintainer: change the test, not Moq | Q5 |
| https://github.com/mockito/mockito/blob/9549ac3d/mockito-core/src/main/java/org/mockito/internal/junit/ (`DefaultStubbingLookupListener`, `UniversalTestListener`), `internal/stubbing/InvocationContainerImpl.java` | code | yes | answer validated at stubbing; strict mismatch thrown, end-of-test report suppressed | Q1, Q4 |
| https://github.com/mswjs/interceptors/blob/dda34203/src/utils/handle-request.ts ; https://github.com/mswjs/msw/blob/e78b1ea0/src/core/experimental/frames/http-frame.ts | code | yes | resolver exceptions coerced to 500 responses | Q2 |
| https://github.com/mswjs/msw/issues/946 , PR #951 | issue/PR | yes | "error" strategy does not fail the test; depends on the client; PR closed | Q5 |
| https://github.com/nock/nock/issues/884 | issue (open) | yes (top + maintainer comments) | disallowed-connect errors handled by app as network errors | Q5 |
| https://github.com/nock/nock/blob/618bb8d0/lib/playback_interceptor.ts , `handle-request.ts` | code | yes | bad reply-callback return throws at request time; unmatched returns 501 | Q2 |
| https://github.com/home-assistant/core/tree/fbfbe487/packages/pytest-homeassistant/pytest_homeassistant (`common.py`, `plugins.py`, `test_util/aiohttp.py`) | code | yes | see Pattern 4. These helpers now live in this package, not `tests/` | peer |
