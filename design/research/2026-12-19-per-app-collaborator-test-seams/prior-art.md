---
topic: "How peers let tests supply doubles for an app's per-instance framework collaborators"
date: 2026-12-19
status: Draft
---

# Prior Art: Test Seams for an App's Per-Instance Collaborators

## The Problem

A framework builds a set of collaborators for each user app: an API client, an event bus, a scheduler, state access, and storage. Tests want doubles for some of them. Two kinds of test want different things:

- An integration harness runs the app's lifecycle and wants the real collaborators, except for the ones that touch the outside world.
- A lifecycle-free unit helper wants plain doubles for all of them, so a test can call one method and assert on what it asked for.

The question is how a double gets into one app. The options are a constructor parameter, a factory method, adopting a pre-built object, an override map, a fake one level below, or no seam at all.

This brief extends `design/research/2026-12-18-resource-construction-peers/research.md`, which covers who constructs children and how peers' tests supply root-level doubles, and `design/research/2026-12-04-test-api-double/research.md`, which covers the shape of the Api double.

## How We Do It Today

`App.__init__` builds `Api`, `Scheduler`, `Bus`, `StateManager` and `Integration` with `self.add_child(cls)`. Each child gets its identity (logger name and owner id) from the app at construction. The `AsyncStore` is built directly. The only seam is `api_factory: type[Resource] | None`, and `AppTestHarness` uses it to inject `RecordingApi`. `RecordingApi` subclasses `Resource`, not `Api`, so the result is cast. There are no doubles for `Bus`, `Scheduler`, `StateManager` or `Integration`. The harness runs the real ones against a real root.

The root uses a different seam. `Hassette` has protected `_build_<service>()` methods, each `return self.add_child(RealClass)`. `HarnessHassette` overrides them, and its switches are set before `super().__init__` runs the builders. The root's own `Bus`, `Scheduler`, `StateManager` and `Api` have no builder.

On the consumer side, hautomate's `bare_app` helper (28 test files) builds apps with `cls.__new__` and assigns `AsyncMock`/`MagicMock` instances to `api`, `scheduler`, `bus`, `integration`, `states`, `hassette`, `store` and `task_bucket`. Its assertions target the app-facing surface: `api.call_service` 66 times, `bus.emit` 21, `scheduler.run_in` 14 and `bus.on_state_change` 10.

## Patterns Found

### P1. Constructor injection of interface-typed collaborators; the unit test builds the app itself

**Used by:** NetDaemon (apps), HA `DataUpdateCoordinator` (partly), appdaemon-testing (the `ad` argument).
**How it works:** The framework builds each app from a per-app DI scope and fills its constructor parameters by type (`IHaContext`, `IScheduler`, `ILogger`). A unit test skips the framework: `new MyApp(mockCtx, testScheduler)`. The same constructor serves production and the test.
**Strengths:** No test-only code in the framework. Doubles are plain interface mocks. Scales to any number of collaborators.
**Weaknesses:** It needs small interfaces and a DI container. The test does the per-app wiring by hand. NetDaemon's `HaContextMock` is `internal`, so users write their own.
**Example:** https://netdaemon.xyz/docs/user/extensions/extensions_scheduling/ ("Unit testing scheduling apps").
**Read:** NetDaemon `ApplicationContext.cs`, `ClassAppFactory.cs`, `DependencyInjectionSetup.cs`, `HaContextMock.cs` (opened); the docs recipe is secondary (search excerpt). HA `update_coordinator.py` `__init__` (opened). appdaemon-testing `pytest/__init__.py` (opened).

### P2. Container-level override map keyed by the original callable or type

**Used by:** FastAPI (`app.dependency_overrides`), python-dependency-injector (`provider.override()`). Litestar's maintainers declined to add one (P7).
**How it works:** A dict on the root (FastAPI) or a stack on each provider. The resolver checks it on every resolution.
**Strengths:** One mechanism at any depth of the graph. Reversible per test. No test branch in production code.
**Weaknesses:** It needs a DI graph to key on. FastAPI keys on callable identity. The map is mutable global state on the app. Hassette has no such registry for app collaborators, so this would have to be built first.
**Example:** FastAPI `docs/en/docs/advanced/testing-dependencies.md`.
**Read:** FastAPI `applications.py` l.986-1006, `dependencies/utils.py` l.795-812 (opened); dependency-injector `providers.pyx` `Provider.override` (opened).

### P3. Overridable factory methods plus assignable properties on the root

**Used by:** faust (`App._new_consumer()`, `_new_producer()`, `_new_transport()`; settable `app.consumer`/`producer`).
**How it works:** Each collaborator is a lazy property that calls an underscore-prefixed `_new_*` factory. A setter lets a test replace it.
**Strengths:** The smallest surface, with no registry.
**Weaknesses:** Private and undocumented for users. Faust's own tests use it, but users get only `Agent.test_context()`. It lives on the root, and faust has one `App` per process, so it never answers the per-instance question.
**Example:** `faust/app/base.py` l.1918-1940, 2060-2105.
**Read:** faust `app/base.py`, `tests/unit/app/test_base.py`, `docs/userguide/testing.rst`, `agents/agent.py` `test_context` (opened).

### P4. Adopt a pre-built instance and attach the framework's collaborators to it

**Used by:** HA (`Entity.add_to_platform_start`; `MockEntityPlatform` and `MockConfigEntry` subclass the real classes), mode (`Service.add_dependency`).
**How it works:** The user or test builds the object, and the framework attaches its collaborators to it afterwards.
**Strengths:** A double of the child is trivial to supply.
**Weaknesses:** It covers only objects the user builds, not a framework's own per-app collaborators. The framework must tolerate half-initialized objects.
**Read:** HA `helpers/entity.py` (opened); mode `services.py` (opened).

### P5. Double one level below: a real per-app object over a fake registry

**Used by:** HA and pytest-homeassistant-custom-component (`async_mock_service` on the real `hass.services`).
**How it works:** The code under test calls the real API object, and a handler swapped into the registry records the calls.
**Strengths:** No seam in the object under test, and real signatures and routing are exercised.
**Weaknesses:** It needs a real root, so it suits integration harnesses only. It works only where a semantic registry already sits under the API. Hassette's `Api` sits on `ApiResource`, which is HTTP/WS-level, and the Api-double brief already argued against HTTP-level fakes for app tests.
**Read:** `pytest_homeassistant_custom_component/common.py` l.380-414 (opened).

### P6. No seam: patch the class at its point of use (limitation accepted)

**Used by:** HA core integration tests (`patch("...<Client>", autospec=True)`), appdaemon-testing and Appdaemon-Test-Framework (class-level patching of `Hass`), pyscript's own tests, and Litestar's maintainers for controllers. Textual's and pyscript's docs offer nothing else.
**How it works:** The test replaces a module or class attribute.
**Strengths:** Zero framework support.
**Weaknesses:** Fragile to import paths. Class-level patches are global, so two apps in one test can't get different doubles. hautomate's `bare_app` is this pattern applied to instance attributes after `__new__`.
**Read:** HA `tests/components/airgradient/conftest.py` (opened, one integration only); appdaemon-testing `hass_driver.py`, Appdaemon-Test-Framework `hass_mocks.py`, pyscript `tests/test_function.py` (opened); Litestar secondary (issue #1787 comment).

### P7. Rebuild with a different dependency set instead of mutating a built app

**Used by:** Litestar (`create_test_client(..., dependencies=...)`; it rejected FastAPI-style overrides in #1787), faust `Agent.test_context()`, the Node-RED test helper.
**How it works:** The test helper builds a fresh root with the test collaborators passed in at construction.
**Strengths:** No mutable override state, and each test has an isolated app.
**Weaknesses:** It needs a construction path that accepts the doubles, and the harness owns the lifecycle.
**Read:** Litestar `testing/helpers.py`, issue #1787 (opened); Node-RED `index.js` l.240-300 (opened).

### P8. The harness owns the runtime; the user never injects

**Used by:** node-red-node-test-helper, Textual `run_test` (swaps only the driver class).
**How it works:** The helper builds the runtime with its doubles already in place and hands back assertion handles.
**Strengths:** Users never need to know where injection happens.
**Weaknesses:** Users can't swap anything the harness didn't anticipate.
**Read:** Node-RED `index.js`; Textual `app.py` l.574, 2133 (opened).

## Anti-Patterns

- **Class-level patching to double a per-instance collaborator.** appdaemon-testing's `setattr(hass.Hass, ...)` is global across instances and persists unless undone.
- **Shipping the test double as internal-only.** NetDaemon's `HaContextMock` is `internal`, and users rebuild it. This is inferred from two sources, not stated by the maintainers.

## Gaps

- No peer matches the exact case: a framework that builds several per-instance collaborators for each user app, with a public seam through which a test hands one app its doubles. NetDaemon comes closest, but it relies on interfaces and a DI container.
- HA's developer testing docs weren't read (the search hit was a 404), so the HA claims rest on source. The NetDaemon docs recipe was read only as a search excerpt. AppDaemon's "no first-party user-app test helper" rests on search excerpts.
- Celery, Starlette and the bot frameworks weren't researched.

## Relevance to Us

- **No peer has a public per-child class parameter on the app's constructor.** The seams that exist are private factory methods (faust), interface constructor injection backed by a DI container (NetDaemon), a test client that rebuilds the app (Litestar), or nothing (Textual, pyscript, AppDaemon). A public `api_cls=`/`bus_cls=` set, or a public components type, would be more surface than any peer carries.
- **The two consumers want different things.** The integration harness (`AppTestHarness`) replaces only `Api` and owns the injection, which is P8: users never pass anything. The lifecycle-free helper (#1331, hautomate's `bare_app`) wants *instances*, namely autospec mocks of the app-facing surface, as NetDaemon's `new MyApp(mock, scheduler)` does. A class seam through `add_child` can't carry a `Mock`, so it serves the harness but not `make_app`. A five-class seam generalizes for a consumer that would never use four of the five classes.
- **Hassette already has P3 at the root.** `HarnessHassette` overrides `Hassette._build_*`. If app children came from the same mechanism, one harness subclass would own every substitution, with no constructor parameter on `App`. That would make the root build an app's children (the app asks its root), which tightens App↔Hassette coupling. But every resource already reads its services off the root (parent D1).
- **The Api-double brief's `FakeApi(Api)`** (subclassing the real class, as HA's `MockConfigEntry` does) would let any seam be typed `type[Api]` instead of `type[Resource]` plus a cast. That belongs to #1347, not here.

## Recommendation

- Keep any app-child seam private to `hassette.testing`. Every peer that has one keeps it private or test-only (faust's `_new_*`, NetDaemon's internal helper, Node-RED's harness), and making it public later is additive.
- Substitute only what a consumer actually substitutes. Today that is `Api` in the harness. Leave the lifecycle-free helper's instance-shaped needs to #1331, which may want a different mechanism (P1's instance injection, or P6 done once inside `hassette.testing`).
- Worth weighing against a constructor parameter: reuse the root's P3 seam (a protected builder that `HarnessHassette` overrides), so the harness has one substitution mechanism.
- Coverage is reasonable for the HA-automation peers and the DI frameworks. Nothing found contradicts these recommendations, but no peer matches the case exactly.

## Sources

**Reference implementations**
- net-daemon/netdaemon `ApplicationContext.cs`, `ClassAppFactory.cs`, `DependencyInjectionSetup.cs`, `HaContextMock.cs`: per-app DI scope, constructor injection, internal test mock.
- fastapi/fastapi `applications.py`, `dependencies/utils.py`: `dependency_overrides` lookup on every request.
- ets-labs/python-dependency-injector `providers.pyx`: stackable `override()`.
- litestar-org/litestar `testing/helpers.py`: `create_test_client(dependencies=...)`.
- MatthewFlamm/pytest-homeassistant-custom-component `common.py`: `async_mock_service`.
- home-assistant/core `helpers/entity.py`, `helpers/update_coordinator.py`, `tests/components/airgradient/conftest.py`: adoption, constructor collaborators, client patching.
- faust-streaming/faust `app/base.py`, `agents/agent.py`; faust-streaming/mode `services.py`: `_new_*` factories, settable properties, `test_context`, `add_dependency`.
- nickw444/appdaemon-testing `hass_driver.py`; HelloThisIsFlo/Appdaemon-Test-Framework `hass_mocks.py`: class-level patching of `Hass`.
- custom-components/pyscript `tests/test_function.py`: class-level patching in its own tests.
- Textualize/textual `app.py`, `docs/guide/testing.md`: `driver_class` seam only.
- node-red/node-red-node-test-helper `index.js`, README: a harness-owned mock runtime.

**Documentation and issues**
- https://fastapi.tiangolo.com/advanced/testing-dependencies/: overrides documented as test-only.
- https://github.com/litestar-org/litestar/issues/1787: maintainers declined an override map.
- https://netdaemon.xyz/docs/user/extensions/extensions_scheduling/ (not opened; search excerpt): the NetDaemon unit-test recipe.
- https://netdaemon.xyz/docs/user/advanced/application_lifecycle/ (not opened; search excerpt): the constructor as the injection point.
- https://appdaemon.readthedocs.io/en/stable/TESTING.html (not opened; search excerpt): about testing AppDaemon itself.
- https://community.home-assistant.io/t/unit-testing-appdaemon-apps/379591 (not opened): users asking how to unit test AD apps.
- https://github.com/vinnie1234/HomeAutomation-NetDaemon/blob/main/CLAUDE.md (not opened; excerpt): a user-built NetDaemon test context.
