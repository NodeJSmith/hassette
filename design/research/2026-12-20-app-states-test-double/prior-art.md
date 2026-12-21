---
topic: "Test double for app.states (StateManager) in make_app"
date: 2026-12-20
status: Draft
---

# Prior Art: Test Double for `app.states` in `make_app`

## The Problem

`make_app` replaces `app.states` with `StatesDouble`, a hand-written wrapper around `create_autospec(StateManager, instance=True)`. `StateManager` is hard to double for three reasons: domains are reached through `__getattr__` (`states.light`), models through a typed subscript (`states[LightState]`), and the class also implements container protocols (`in`, iteration). Every round of review has found another gap in what the wrapper gives back by hand. The mock API was rejected (fixed). `__getattr__` recursed during copy and pickle (fixed). `isinstance` is False (accepted, KI-001). PR #4911 found the latest: `__contains__`/`__iter__` aren't forwarded, so `LightState in app.states` falls back to `__getitem__(0)` and raises `TypeError`. The question is how comparable projects double an object like this, and whether they guard against these failures at all.

## How We Do It Today

`StatesDouble` (`src/hassette/testing/make_app.py`) holds the autospec plus the app's real, unstarted `StateManager`. It asks the real manager which names are domains, then lazily caches one `DomainStates` autospec per domain and per model. Design D3 chose the wrapper because autospec sees only class attributes, so it can't know `states.light`. It creates domains lazily because building all 63 domain autospecs up front cost about 220 ms per test. It rejected patching the mock's class to hook `__getattr__`, because that relies on mock internals. A `MagicMock` subclass was never considered. `AppTestHarness` instead uses a real `StateManager` over a seeded `StateProxy`.

## Patterns Found

### P1. Autospec the real class, attach dynamic children by assignment
**Used by:** unittest.mock documentation (the officially recommended workaround).
**How it works:** `m = create_autospec(StateManager, instance=True)`, then `m.light = create_autospec(DomainStates, instance=True)` or `m.configure_mock(light=...)`. The magics the spec class defines (`__contains__`, `__iter__`, `__getitem__`) become configurable on the mock through `_mock_set_magics`.
**Strengths:** No wrapper class, so `isinstance`, `reset_mock` and `mock_calls` just work, with no `__getattr__` recursion or copy/pickle problem. `in` and iteration are configurable by `m.__contains__.return_value` and `m.__iter__.return_value`. Probed on 3.14.5.
**Weaknesses:** Every domain has to be attached eagerly (no lazy per-domain creation), and `spec_set=True` blocks the attach. `__getitem__` keyed by type has to be configured with `side_effect`. A spec class without `__iter__` or `__contains__` still hits the endless sequence-protocol fallback.
**Example:** a probe autospeccing a class with `__getattr__`, `__getitem__`, `__contains__` and `__iter__` (see Sources); docs page above.
**Read:** unittest.mock docs "Autospeccing" section (opened); CPython `mock.py` lines 2187-2205 (opened); probes (ran).

### P2. Subclass NonCallableMagicMock with spec and override `__getattr__`
**Used by:** [no source found] in peer projects. Verified against hassette's `StateManager` by the probe below (Verification probe).
**How it works:** a subclass creates children lazily on unknown names, the way hassette's wrapper does.
**Strengths:** lazy per-domain doubles.
**Weaknesses:** `__getattr__` on a mock class interacts with mock's own `_mock_*` lookups, and the docs list `__getattr__` as unsupported to configure. The probe found two costs: plain `spec=` drops signature checking on the spec's methods, and a `__getattr__` override is undocumented mock territory. Underscore names must raise before any lookup that could recurse during `copy`.
**Example:** [no source found]
**Read:** CPython `mock.py` `NonCallableMock.__getattr__`; the verification probe below.

### P3. Protocol/adapter as the spec for dynamic clients
**Used by:** the python-testing-debugging.com blog (boto3 example). [no source found] in the peer projects.
**How it works:** declare a `Protocol` with the methods and container dunders the code under test uses, then `create_autospec(Proto, instance=True)`.
**Strengths:** the same declaration types the production code and constrains the double. Dunders you declare are configurable.
**Weaknesses:** the Protocol can drift from the real class, which needs an integration test to catch. For hassette it would duplicate `StateManager`'s surface.
**Example:** https://python-testing-debugging.com/advanced-mocking-test-doubles-in-python/autospec-strict-mocking/autospeccing-clients-that-use-getattr/
**Read:** secondary: exa highlights of the page, not the full page.

### P4. In-memory fake seeded with state, instead of mocks
**Used by:** AppDaemon-Test-Framework (a dict behind a patched `get_state`), pyscript (real HA `hass.states` in tests).
**How it works:** the test seeds entity state and the code under test runs against a working fake or the real component. Calls are asserted on separately, or not at all.
**Strengths:** `in`, iteration, subscripts and attribute access behave like the real thing, so none of the mock-protocol failure modes exist. There is no mock API (`reset_mock`) to collide with.
**Weaknesses:** you build and maintain the fake. In AppDaemon's case it is cheap because the API is function-shaped. It doesn't give call-signature checking unless combined with autospec on the entry points.
**Example:** https://github.com/FlorianKempenich/Appdaemon-Test-Framework (`given_that.py`)
**Read:** `appdaemontestframework/given_that.py` lines 15-70 (opened); `hass_mocks.py` (grepped for autospec patching). pyscript: secondary, `tests/` grep only.

### P5. Mock a static interface; generate typed entities
**Used by:** NetDaemon (Moq `Mock<IHaContext>` plus codegen'd entity types).
**How it works:** the double implements an interface with a few members. Typed entity classes are generated, so there is no dynamic attribute access or subscript-by-type to fake.
**Strengths:** no dynamic-access problem exists.
**Weaknesses:** needs a static typed language or a code generator, so it isn't transferable to a `states.light` style API without giving that API up.
**Example:** `HaContextMock.cs` in net-daemon/netdaemon.
**Read:** `src/HassModel/NetDaemon.HassModel.Tests/TestHelpers/HassClient/HaContextMock.cs` (opened).

### P6. Accept and document the limitation
**Used by:** unittest.mock itself (autospec does not see dynamic attributes; magics outside the spec are absent; `__instancecheck__` unsupported). Hassette did this for `isinstance` (KI-001) before the `StatesDouble` rework.
**How it works:** document it and tell users to set attributes manually.
**Strengths:** zero machinery.
**Weaknesses:** no peer project documents guarding the endless `__getitem__` fallback. It simply surfaces as a hang.
**Example:** https://docs.python.org/3/library/unittest.mock.html
**Read:** docs (opened).

## Anti-Patterns

- Autospeccing a class that defines `__getitem__` but not `__iter__`/`__contains__` and then iterating or using `in` unguarded. It never terminates and leaks memory (probe 3). A test-double guard should raise a clear TypeError instead.
- Autospeccing a `__getattr__`-based client and assuming strictness. The mock accepts or rejects names regardless of the real dynamic names (source 4).

## Gaps

- Home Assistant core `tests/common.py` and the `hass` fixture: my raw fetch returned nothing usable, so I did not read it. Left out rather than claimed.
- Node-RED `node-red-node-test-helper`, pytest-mock and decoy: not opened.
- Peers: AppDaemon (via the test framework), pyscript and NetDaemon were checked. None has a manager/registry object with dynamic `__getattr__`, subscript-by-type and container dunders, so none of them guards against these failure modes. They avoid the problem (function-shaped API, real fixtures, static interfaces).

### Verification probe (this brief)

A bounded probe (`timeout 10`, 500 MB cap) of P2 against hassette's real `StateManager` on CPython 3.14.5 used `class StatesMock(NonCallableMagicMock)` with `spec=StateManager` and a `__getattr__` that first calls `super().__getattr__` and, on `AttributeError`, lazily attaches a `create_autospec(DomainStates)` for known domains. Every check passed except one:

- Each domain is created once, and a `return_value` set on it sticks.
- An unknown domain raises `AttributeError`, and so does a private name.
- `isinstance(m, StateManager)` is True.
- `LightState in m` is False by default and configurable through `m.__contains__.return_value`. Iteration is configurable through `m.__iter__.return_value`.
- `m[LightState]` is stable.
- `copy.copy` works.
- `reset_mock()` also resets the attached domain children.
- **Gap:** `StateManager`'s own methods aren't signature-checked, because `spec=` doesn't do what `create_autospec` does. `m.is_home("a", "b", "c")` was accepted.

So P2 works. The open cost is signature checking on `StateManager`'s methods, which the current wrapper has through its inner autospec.

## Relevance to Us

None of the peers faces this problem, because none has a manager like this. AppDaemon's API is function-shaped and patched with a dict-backed `side_effect`. NetDaemon mocks a small static interface over generated typed entities. pyscript tests against HA's real state machine. Peers avoid the problem through API shape; none builds machinery for it.

The repeated findings all come from one cause: `StatesDouble` is not a mock, so every mock behavior (mock API, `isinstance`, magic methods, safe copy) has to be re-provided by hand. Forwarding `__contains__`/`__iter__` adds a fourth by-hand patch, and the dunders still couldn't be configured. P1/P2 makes `app.states` an actual mock specced on `StateManager`. That fixes three of the four findings for free (mock API, `isinstance`/KI-001's first half, magic-method protocols). The fourth, the copy recursion, is also gone in the probe. The wrapper class goes away, and the only custom code left is the lazy-domain hook.

P4 (a real `StateManager` over a seeded proxy, as `AppTestHarness` does) is the other coherent option. It is what HA core and pyscript effectively do. But it changes `make_app`'s contract from "every collaborator is a mock" to "states is a fake you seed", which is a design change to D3, not a fix.

## Recommendation

Replace the `StatesDouble` wrapper with a `NonCallableMagicMock` subclass specced on `StateManager` that lazily attaches `DomainStates` autospecs in `__getattr__` (P2, verified above). It keeps the existing behavior (lazy domains, the real manager deciding which names are domains, stable children, `reset_mock` reaching them). It also makes `in`, iteration, `isinstance`, the mock API and copy work the way any autospec does, with no per-protocol forwarding. Two costs to decide on:

1. **Method signature checking.** Plain `spec=` loses it for `StateManager`'s own methods. It can be restored by attaching `create_autospec`'d methods for the spec's callables when the double is built, which is cheap since there are few. Or accept the loss and document it.
2. **Subclassing a mock.** Mock's `__getattr__` is a documented extension point only for `_get_child_mock`. Overriding `__getattr__` on a subclass is undocumented but stable in CPython. D3 rejected patching the mock's *class*; a subclass is a narrower dependence on mock internals, but still a dependence.

If neither cost is acceptable, the peer-backed fallback is P6: forward the two dunders, and document in `make-app.md` Limits that `in`/iteration on `app.states` can't be configured.

## Sources

**Reference implementations**
- https://github.com/FlorianKempenich/Appdaemon-Test-Framework — `given_that.py`, `hass_mocks.py`: autospec-patched `Hass` methods with a dict-backed `get_state`.
- https://github.com/net-daemon/netdaemon — `HaContextMock.cs`: Moq over a small static `IHaContext`.
- https://github.com/custom-components/pyscript — `tests/`: real HA `hass` fixture (grepped only).
- CPython `Lib/unittest/mock.py` (3.14.5) — `_mock_set_magics`: an autospec's magic methods follow the spec class's own.

**Blog posts and writeups**
- https://python-testing-debugging.com/advanced-mocking-test-doubles-in-python/autospec-strict-mocking/autospeccing-clients-that-use-getattr/ — Protocol-as-spec for `__getattr__` clients (not opened; highlights only).
- https://stackoverflow.com/questions/31709792/ — autospec only sees static attributes; set the missing ones yourself (not opened; highlights only).

**Documentation**
- https://docs.python.org/3/library/unittest.mock.html — Autospeccing limitations and magic-method support.
