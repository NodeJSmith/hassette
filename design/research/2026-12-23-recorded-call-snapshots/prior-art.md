---
topic: "How call-recording test doubles keep recorded history truthful"
date: 2026-12-23
status: Draft
---

# Prior Art: How call-recording test doubles keep recorded history truthful

Extends `design/research/2026-12-04-test-api-double/research.md` and
`design/research/2026-12-11-test-double-call-vocabulary/prior-art.md`. Written for #1349.

## The Problem

A recorder that stores the caller's own dict shows whatever that dict became later, not what was sent. Tests then
pass or fail for the wrong reason. Fixing it raises follow-on questions: how deep to copy, what to do with values
that can't be copied, and whether records also need protection from the test that reads them.

## How We Did It Before #1349

- `ApiCall` (`src/hassette/testing/api_call.py`) is a mutable dataclass with `args` and `kwargs`. Assertions read only `kwargs`.
- `RecordingApi` deep-copies `target`, `attributes`, `event_data` and notify's `data`, with no fallback. The `**data` of
  `call_service`, `turn_on`, `turn_off` and `toggle` is stored by reference.
- `get_calls()` returns a new list of the same records, and its docstring says callers may modify it safely.
  `.calls` is the live list.
- Production sends these payloads as JSON. `send_json` lets the `TypeError` for an unserializable payload propagate
  (`src/hassette/core/websocket_io.py`).

### Peer comparison

(1) record-time copy, (2) what a reader gets, (3) uncopyable / identity values, (4) args+kwargs or normalized, (5) history container.

| Project | (1) | (2) | (3) | (4) | (5) |
|---|---|---|---|---|---|
| `unittest.mock` (and pytest-mock) | reference | same objects, mutable | n/a; identity is the stated reason | raw `(args, kwargs)`; signature-bound only when comparing, if spec'd | live `list` subclass |
| copyingmock / docs `CopyingMock` | `deepcopy(args)`, `deepcopy(kwargs)` | copies, mutable | no handling: raises | as mock | as mock |
| HA `async_mock_service` | top level of `data` copied into `ReadOnlyDict`; nested by ref | same `ServiceCall`; top-level read-only | n/a | one `data` mapping | plain live list returned to test |
| HA `async_capture_events` | reference (`Event.data = data or {}`) | mutable | n/a | one `data` | live list |
| HA `AiohttpClientMocker` | reference | mutable tuples | n/a | positional tuple `(method, url, data, headers)` | live `mock_calls` |
| AppDaemon Test Framework, appdaemon-testing | reference (`unittest.mock`) | mutable | n/a | raw | mock's |
| pyscript | ships no double (its own test does `dict(call.data)`) | - | - | - | - |
| NetDaemon (Moq 4) | reference (argument array) | `IReadOnlyList<object>` view; `object[]` on the class | n/a | positional array | read-only interface; enumeration is a snapshot of the array |
| NSubstitute | reference | mutable objects | n/a | positional array | `AllCalls()` returns `.ToArray()` |
| FakeItEasy, Mockito | reference (Mockito's internal `ClonesArguments` is opt-in-style, shallow) | mutable | documented | positional / method-bound | not checked |
| Node-RED test helper | sinon spies, reference (the runtime itself clones some messages) | mutable | n/a | positional | sinon's |
| Sinon, Jest, Vitest | reference | live arrays | cited as reason not to clone | positional | live arrays |
| Jasmine | reference; opt-in `saveArgumentsByValue` (one level per arg, custom cloner allowed) | mutable | custom cloner is the escape | positional | `calls.all()` returns the raw array |
| Django `mail.outbox` | `deepcopy(message)` | the stored copy, mutable | raises | n/a (one message object) | live list |
| Django test client context | shallow `copy(context)` | mutable | n/a | n/a | list |
| structlog `capture_logs` | new dict per event (shallow) | mutable | n/a | positional merged into one `event_dict` | live list; `CapturingLogger` keeps `(name, args, kwargs)` |
| respx | the serialized request object | `Call` NamedTuple; request mutable | n/a | request object | live mutable `CallList(list)` |
| responses | the request object (kwargs by ref) | `Call` NamedTuple | n/a | request object | `CallList(Sequence)`: live, no mutators |
| pytest-httpx | request, body read into bytes first | `httpx.Request` | n/a | request object | getter returns a new list; private storage |

## Patterns Found

### 1. Store references, document it (the majority)
- **Used by:** unittest.mock, pytest-mock, Sinon, Jest, Vitest, NSubstitute, FakeItEasy, Mockito, Moq, HA `async_capture_events`/`AiohttpClientMocker`, both AppDaemon test libraries, structlog `CapturingLogger`.
- **How it works:** the recorder keeps what it was handed. The fix is left to the user: copy in a `side_effect`, or an opt-in capture transform.
- **Strengths:** identity assertions work, nothing can raise at record time, no cost.
- **Weaknesses:** a mutation after the call rewrites history, and tests fail or pass wrongly. It is reported again and again (CPython 6 issues, Jest, Sinon, Vitest).
- **Maintainer statements:**
  - Michael Foord (voidspace), CPython #72505: "This is a deliberate design decision of mock. Storing references works better for the more general case, with the trade-off being that it doesn't work so well for mutable arguments."
  - same, #76813: "identity checks now fail / deep copying is slow / deep copying doesn't work on arbitrary objects. So deep copying by default isn't a good idea."
  - asvetlov, #128254 (closed not planned, 2024-12-25): "Agree with `wont fix` decision; the ship has sailed decades ago. The changing to deep-copy is not backward compatible."
  - cpojer, jest #434: "Cloning here would be too expensive for performance."
  - mantoni, sinon #665: "it's very hard to make copies of objects in a reliable way ... It's a can of worms."
  - sheremet-va, vitest #7229: "Spies in Vitest are not time machines ... This works as intended."
  - NSubstitute docs: "The alternative of storing deep-cloned snapshots of every argument to every call received is fairly impractical ... Storing snapshots would also lead to the same confusion in the reverse situation".
- **Caveat on transfer:** these are general-purpose mocks that must accept any object. Several reasons (identity, arbitrary types, back-compat) weigh less for a double whose method signatures are a closed, mostly JSON-shaped API. That is my inference, not a maintainer statement.
- **Read:** see Sources rows.

### 2. Deep copy at record time
- **Used by:** Django locmem `mail.outbox`, copyingmock and the CPython docs recipe, pytest-httpx (the stubbed response `json` only, `_httpx_mock.py#L75`).
- **How it works:** `msg_copy = copy.deepcopy(message); mail.outbox.append(msg_copy)`. No `try`, no fallback in either Django or copyingmock.
- **Strengths:** history matches what a real transport would have sent. Django accepted this as a fidelity bug: "Changing email object after sending mutates mail in mail.outbox" (#34904).
- **Weaknesses:** an uncopyable value anywhere in the graph turns a passing test into a crash inside the double. djoser #842 is such a report: `PicklingError: Cannot pickle ResolverMatch` in users' tests after upgrading to Django 5.1.
- **Stdlib behavior measured (3.14.8):**
  - Raise `TypeError`: lock, generator, module, open file, memoryview, `mappingproxy`, and any container holding one.
  - Returned as the same object: functions, lambdas.
  - **Bound methods are deep-copied together with `__self__`** (`type(x)(x.__func__, deepcopy(x.__self__, memo))`). A callback or app method inside an argument clones the whole owning object, or fails on whatever it holds.
  - `object()` sentinels and other identity-equality objects compare unequal to their copy.
- **Not found:** any test double that deep-copies and falls back to the reference on failure `[no source found]`.

### 3. Copy only the outer container(s)
- **Used by:** HA `ServiceCall` (`ReadOnlyDict(data or {})`, one level), Jasmine opt-in `shallowCopyArgs`, Django test client `copy(context)`, structlog (`_context.copy()` + update), NSubstitute `GetArguments` (copies the array only, to protect `GetOriginalArguments` from ref/out writes).
- **How it works:** new top-level dict/array, leaves and nested containers by reference.
- **Strengths:** cannot raise on leaf values, identity preserved.
- **Weaknesses:** nested mutation still leaks (the dev.to Jasmine post is exactly this surprise).
- **Recursive containers-only copy with leaves by reference:** no test double found doing it `[no source found]`. The nearest stdlib analogue is `dataclasses.asdict`, which rebuilds dict/list/tuple/namedtuple/defaultdict recursively but *deep-copies* leaves. Its special cases show what a hand-written walker has to cover (namedtuple, defaultdict, dict/list subclasses; also cycles and shared references).

### 4. Snapshot by serialization
- **Used by:** pytest-httpx, respx, responses (HTTP level); HA's `State.as_dict` caching is a related but production case.
- **How it works:** the arguments are already bytes by the time they are recorded (`request.read()` then append).
- **Strengths:** truthful for free, no copy policy.
- **Weaknesses:** only at a wire boundary; readers get encoded forms (string keys, no tuples, no object identity).
- **Read:** `_httpx_mock.py#L156`, respx `models.py`, responses `__init__.py`.

### 5. Way out: top-level read-only, or nothing
- **Used by:** HA `ReadOnlyDict` (only real read-only mapping found); NamedTuple records in respx/responses/structlog (record fields fixed, contents mutable); Moq's read-only interface.
- **How it works:** HA uses a `dict` subclass whose mutators raise, with custom `__copy__`, `__deepcopy__`, `__reduce__`.
- **Origin:** PR #65693 (Feb 2022), "Protect state.as_dict from mutation": "State objects cache their `as_dict` output. [a user] noticed that the Tuya diagnostics was mutating this, impacting the cache." It was a production cache-corruption fix that the service-call double inherits, not a test-double feature.
- **Upkeep:** later fixes for (deep)copy (#118204, 2024), in-place `|=` (#187625) and unpickling (#187628), both 2026.
- **`MappingProxyType` in a frozen dataclass (measured):** `== dict` is True, but `copy.deepcopy(record)` and `dataclasses.asdict(record)` raise `TypeError: cannot pickle 'mappingproxy' object`, `json.dumps` of it raises, and the frozen record is still unhashable when a field holds a dict. HA's dict-subclass avoids the first three.
- **Copy on every read, or recursive freezing:** not found in any recorder read `[no source found]`.

### 6. History container
- **Live mutable list (most common):** unittest.mock `call_args_list`, HA helpers, respx, structlog, Django outbox, Jest/Vitest/Sinon. Tests use the mutability: `outbox.clear()`-style reset, and helpers that hand the list to the test before any call happens (HA's "set up a fake service & return a calls log list").
- **Read-only facade over private storage:** responses (`Sequence` subclass exposed by a `calls` property; live, no mutators), Moq (`IReadOnlyList`).
- **Getter returning a fresh list:** pytest-httpx `get_requests()`, NSubstitute `ReceivedCalls` via `ToArray()`.
- **Weaknesses:** a tuple or copy is not live, so a reference held before the call never updates. A live `Sequence` view keeps that and blocks `append`/`clear`, but is not `== []` to a list unless it implements equality (responses' `CallList` defines no `__eq__` in the part read).
- **Read:** Sources rows.

### 7. args+kwargs vs one normalized mapping
- **Raw at record, normalize at compare:** unittest.mock. `_call_matcher` runs `sig.bind(*args, **kwargs)` when the mock has a spec, so `f(1, b=2)` and `f(a=1, b=2)` match; without a spec they do not. It does not apply defaults. CPY/Lib/unittest/mock.py#L910.
- **One mapping at record:** HA `ServiceCall.data` (target merged in: `service_data.update(target)`; note it mutates the caller's dict when one was passed), structlog `event_dict` (positional message becomes `event`).
- **Positional array bound to method metadata:** Moq, NSubstitute, Mockito, FakeItEasy.
- **Raw, unnormalized:** AppDaemon Test Framework; its `turned_on` assertion checks two spellings (covered in the 2026-12-11 brief).
- **Trade-off:** normalizing at record loses how the call was spelled; normalizing at compare keeps it but needs custom matching and leaves direct `.args`/`.kwargs` reads spelling-dependent. For variadic `**data`, a single mapping needs a rule for name collisions with named parameters `[no source found]`.

## Anti-Patterns

- **Unguarded `deepcopy` of an open-ended argument graph:** djoser #842; the measured list above.
- **Copying some argument paths and not others:** no peer found doing this deliberately; it makes truthfulness depend on which method was called `[no source found]`.
- **Read-only wrapper assumed to be deep:** `ReadOnlyDict` and `MappingProxyType` guard one level only.

## Emerging Trends

- Documentation over behavior change in the JS runners: Vitest added a "Objects are Stored by Reference" warning; CPython invited a doc PR on #128254.
- The fidelity-driven exception: Django changed `mail.outbox` to snapshot (2023) where the double stands in for a transport that serializes. A HA API double stands in for a websocket send, which also serializes (my inference).

## Gaps

- Moq issue searches failed (`gh search issues` returned "Invalid search query" for moq repos), so requests or refusals there are unverified. No NSubstitute issue was found by one search; its docs page stands in.
- botocore `Stubber` was not re-opened (the 2026-12-11 brief covers it: checks params at call time). celery was not read; kombu's producer serializes bodies before the memory transport stores them (`kombu/messaging.py#L460`), but it is a transport, not a call recorder.
- FakeItEasy and Mockito history-container types were not checked.
- Django's `Context.__copy__` was not opened, so how deep `copy(context)` goes is unverified.

## Relevance to Us

- **Copying when a call is recorded fits us, though most mocks decline it.** Their reasons are identity assertions,
  arbitrary objects and backward compatibility. Our payloads are JSON-bound, so those reasons mostly don't apply.
  The closest peer is Django's `mail.outbox`, which also stands in for something that serializes, and it deep-copies.
- **An uncopyable value needs no fallback, with one exception.** No peer has one. Locks and generators also fail in
  production's WebSocket writes, when the payload is serialized, so an error from the double is faithful there. (`set_state` goes
  over REST, which stringifies them instead.) The exception is a non-dict mapping such as `MappingProxyType`: `deepcopy`
  rejects it, but production's `unwrap_secrets` turns it into a dict and sends it, so the recorder must do the same. djoser #842 is less of a warning here: its
  uncopyable value was template context that never went over the wire.
- **Protecting records from the reader is more than peers do.** No recorder that was read copies on read or freezes
  recursively. HA's one-level `ReadOnlyDict` came from a production cache bug, not from testing.
- **`MappingProxyType`, suggested by the 2026-12-04 brief, has costs that brief didn't list.** It can't be deep-copied
  or passed to `json.dumps`, nested values stay mutable, and pytest drops its per-key diff when a proxy is compared
  with a dict (checked locally).
- **One name-to-value mapping matches HA's `ServiceCall.data`,** and it is the only form our assertions read.

## Recommendation

1. Deep-copy every recorded argument in one place, with no fallback (Django), converting mappings to dicts first.
2. Record one normalized mapping and drop `args` (HA).
3. Don't protect records on read. Keep `.calls` a live list and correct the `get_calls()` docstring, which promises
   more than any peer delivers.

This is less machinery than #1349's acceptance criteria and the 2026-12-04 brief propose.

## Sources

Permalink bases (the commit read):

- CPY = https://github.com/python/cpython/blob/3b3c9490ddd449dff835be240884d77e9dedcd26
- HA = https://github.com/home-assistant/core/blob/2342aed0e50bb5cc5e28b76353e7e8e23c3072a7

All "Opened: yes" unless said otherwise.

| Source | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| CPY/Lib/unittest/mock.py#L1192 , #L910 | code | yes | stores refs; `_call_matcher` does `sig.bind` at compare time | a, c, d |
| CPY/Doc/library/unittest.mock-examples.rst#L851 | docs | yes | hazard + `CopyingMock` recipe | a |
| https://github.com/python/cpython/issues/72505 , /76813 , /77490 , /77848 , /82527 , /128254 ; https://bugs.python.org/issue28848 | issues | yes | all declined | a |
| https://github.com/wimglenn/copyingmock/blob/1e387568a365b2d93bb4bda256a3aaf1b83ec8d9/copyingmock.py#L12 | code | yes | bare deepcopy, no fallback | a |
| https://github.com/pytest-dev/pytest-mock/issues/37 | issue | yes (maintainer comments) | open; "not used that much"; default-on rejected | a |
| HA/homeassistant/core.py#L2681 , #L1452 , #L3024 | code | yes | `ServiceCall` shallow read-only; `Event.data` by ref | a, b |
| HA/homeassistant/util/read_only_dict.py#L13 | code | yes | dict subclass, shallow | b |
| https://github.com/home-assistant/core/pull/65693 | PR | yes | where `ReadOnlyDict` came from | b |
| https://github.com/home-assistant/core/pull/187625 , /187628 , commit 9dc580e5 (#118204) | PR/history | 187625 body; others titles only | follow-up holes: `|=`, unpickling, (deep)copy | b |
| HA/packages/pytest-homeassistant/pytest_homeassistant/common.py#L394 , #L1658 ; test_util/aiohttp.py#L164 | code | yes | plain lists, references | a, c |
| https://github.com/django/django/blob/bb4be85f88aa6535bcebf2cf2f7ea5661d8b45b5/django/core/mail/backends/locmem.py#L33 ; https://code.djangoproject.com/ticket/34904 ; https://github.com/django/django/pull/17377 | code/ticket | code, ticket yes | snapshot added 2023 after a report | a |
| https://github.com/sunscrapers/djoser/issues/842 | experience report | yes | `PicklingError` in users' tests after upgrading to Django 5.1; fixed in djoser 2.3.1 | a (uncopyable) |
| https://github.com/django/django/blob/bb4be85f88aa6535bcebf2cf2f7ea5661d8b45b5/django/test/client.py#L277 | code | yes | "copied so that it is an accurate representation at the time of rendering" | a |
| https://github.com/jestjs/jest/issues/434 , /10373 , /6438 ; packages/jest-mock/src/index.ts#L762 | issues/code | yes | declined; opt-in idea never landed | a |
| https://github.com/vitest-dev/vitest/issues/7229 , /8376 ; docs/api/mock.md#L483 | issues/docs | yes | "works as intended"; documented | a |
| https://github.com/vitest-dev/vitest/discussions/5443 | discussion | metadata only | request to document | a |
| https://github.com/sinonjs/sinon/issues/571 , /583 , /665 , /184 , /1328 ; src/sinon/proxy-invoke.js#L41 | issues/code | yes | declined repeatedly | a |
| https://github.com/jasmine/jasmine/blob/52234fe7730efa27cf88415dfe85597482f17a51/src/core/CallTracker.js#L128 ; src/core/util.js#L14 | code | yes | opt-in shallow clone | a |
| https://github.com/nsubstitute/NSubstitute/blob/18826c8c0b432a57980fc8a0707fa4cfe1b7844c/docs/help/argument-matchers/index.md | docs | yes | explicit refusal with reasons | a |
| https://github.com/FakeItEasy/FakeItEasy/blob/654cf9a2a02d2ccfbd549d98957eef8f87791850/docs/capturing-arguments.md#L67 | docs | yes | "Argument capture is shallow"; opt-in "freezer" | a |
| https://github.com/mockito/mockito (InterceptedInvocation.java#L50, ClonesArguments.java) | code | yes | refs; a shallow field-copy answer exists, no other reference to it found in main sources | a |
| https://github.com/devlooped/moq tag v4.20.72, src/Moq/Invocation.cs#L36 , InvocationCollection.cs#L125 | code | yes | refs; read-only history interface | a, c |
| https://github.com/lundberg/respx/blob/57d8c29705fdbbaeb5cd216f1ea3bb0386d7ba16/respx/models.py#L63 , router.py#L52 | code | yes | live mutable list | c |
| https://github.com/getsentry/responses/blob/4aa6ed215dd31386a3dc131410bab779d9b80983/responses/__init__.py#L270 | code | yes | `Sequence` facade | c |
| https://github.com/Colin-b/pytest_httpx/blob/be48b5f68de5519cf279a2be61a520d3e2db5a9d/pytest_httpx/_httpx_mock.py#L283 | code | yes | getter-only | c |
| https://github.com/hynek/structlog/blob/3403c4e52671e1945ba2cd354f5b69589c17ef38/src/structlog/testing.py#L61 | code | yes | live list | c, d |
| https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/90515787e200d7fc3ee8affb6fae9ad9852c707e/appdaemontestframework/hass_mocks.py#L116 | code | yes | autospec mocks | a, d |
| https://github.com/nickw444/appdaemon-testing/blob/19a0cbaf0a15f67ec42cbbe4c1d5a28a3c2c96c4/appdaemon_testing/hass_driver.py#L28 | code | yes | `mock.Mock()` | a |
| https://github.com/AppDaemon/appdaemon (cd4395d3) | code tree | yes | no user-facing testing helper found in the tree; its tests use `AsyncMock` | peers |
| https://github.com/custom-components/pyscript/blob/2094dfa8aa981f62d8571c25a4bf9da53b411d3d/tests/test_state.py#L82 | code | yes | no double | peers |
| https://github.com/net-daemon/netdaemon (1a84450e) HaContextMock.cs | code | yes | test-internal Moq wrapper | peers |
| https://github.com/node-red/node-red-node-test-helper/blob/88c6ee7c8ed1aa4da78f8bf3b59c1baa2aa70d29/index.js#L208 ; node-red Flow.js / Node.js / util.js (HEAD 3d7a7c4b) | code | yes | sinon spies; runtime `cloneMessage` | peers |
| https://github.com/home-assistant/frontend (3ad0e156) src/fake_data/provide_hass.ts#L562 | code | yes | fake `callService` records nothing | peers |
| CPython Lib/copy.py `_deepcopy_method` | code | yes | deepcopy of a bound method copies `__self__` | a |
| https://blog.buffashe.com/en/2026/12/python-mock-argument-snapshot/ | blog (self-declared AI-assisted) | yes | snapshot only the fields you need | weak |
| https://dev.to/alexeyfeigin/jasmine-gotcha-spyon-and-callthrough-makes-only-a-shallow-copy-of-arguments-5108 | blog | yes | a shallow snapshot still surprises on nested mutation | a |
