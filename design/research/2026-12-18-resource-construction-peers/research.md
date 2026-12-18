---
topic: "how peer frameworks construct component trees: children, constructor contract, root construction, test doubles"
date: 2026-12-18
status: Draft
---

# Prior Art: Resource Construction in Peer Frameworks

Feeds #4877 (questions 2-5). Question 1 (locator vs. injected dependencies) and composition roots in general are in `design/research/2026-05-02-composition-root-patterns/research.md`; not repeated here.

Sources are read from shallow clones at these commits: HA core `3ea0e27`, NetDaemon `1a84450`, AppDaemon `67e6814`, appdaemontestframework `9051578`, mode `5ec3cd4`, faust-streaming `fbe3bd2`. Links below are permalinks at those commits (`HA`, `ND`, `AD`, `ADT`, `MODE`, `FAUST` abbreviate the repo base).

- HA = https://github.com/home-assistant/core/blob/3ea0e2744653ba26959088b8b6745e6f84fdf202/
- ND = https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/
- AD = https://github.com/AppDaemon/appdaemon/blob/67e68147c0dc99c30279366993ffeba10db490da/
- ADT = https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/90515787e200d7fc3ee8affb6fae9ad9852c707e/
- MODE = https://github.com/faust-streaming/mode/blob/5ec3cd4a23b4c125b928c26bed54f25d24bdaedb/
- FAUST = https://github.com/faust-streaming/faust/blob/fbe3bd23962fe381762ed9ffe46df1fbe222dc14/

## The Problem

Hassette's `Resource.__init__(hassette, task_bucket, parent)` builds a task bucket and logger; `add_child(ChildClass, **kw)` constructs the child itself (`resources/base.py:313`); `Hassette.__init__` leaves ~27 slots `None` and `wire_services()` fills them (`core/core.py:181`); `App.__init__` builds `Api`, `Scheduler`, `Bus`, `StateManager` (`app/app.py:158`); `Bus.__init__` registers a removal callback with `BusService` (`bus/bus.py:147`). The owner's `on_initialize` runs before its children initialize (`Resource._initialize_body`, `base.py:564`: hooks, then `initialize_children`), yet `App.on_initialize` already calls `self.bus.on_state_change(...)`.

The design question is not "DI or not". It is three narrower things the peers answer differently: who picks a child's class and whether the parent can adopt a ready-made one; what a constructor may touch; and whether the root is born whole. The coupling that hurts most is the last: tests need a half-built `Hassette`.

The peers matter because their answers are shaped by the same constraint hassette has: a long-lived async tree, user code that subscribes early, and tests that need a tree without its I/O.

## Q2: Who constructs a child and picks its class

| Peer | Answer | Source |
|---|---|---|
| HA core, root-owned services | Root builds them by class in its own `__init__`, passing itself: `self.bus = EventBus(self)`, `self.services = ServiceRegistry(self)`, `self.states = StateMachine(self.bus, self.loop)`. No substitution seam. | HA `homeassistant/core.py#L466-L480` |
| HA core, entities | **Caller builds, parent adopts.** An integration constructs `Entity` instances (no `hass` yet) and hands them to `async_add_entities`; the platform then calls `entity.add_to_platform_start(hass, platform, ...)`, which assigns `hass`/`platform`. | HA `homeassistant/helpers/entity.py#L1462-L1479` |
| NetDaemon, apps | **Container builds, composition root picks the class.** `ClassAppFactory.Create` is `ActivatorUtilities.CreateInstance(provider, type)` from a fresh per-app DI scope; the app's constructor declares `IHaContext` etc. The user's `Program.cs` is the root. | ND `src/AppModel/NetDaemon.AppModel/Internal/AppFactories/ClassAppFactory.cs#L7-L10`, `.../Internal/Context/ApplicationContext.cs#L12-L27` |
| NetDaemon, internal children | Parent builds by class, by hand, when there is a cycle: `Registry = ActivatorUtilities.CreateInstance<HaRegistry>(serviceProvider, this)` with the comment "The HaRegistry needs a reference to this AppScopedHaContextProvider And we need the reference to the AppScopedHaContextProvider here. Therefore we create it manually". | ND `src/HassModel/NetDaemon.HassModel/Internal/AppScopedHaContextProvider.cs#L33-L37` |
| AppDaemon, subsystems | Root builds all by class in `__init__`, each `Sub(self)`: `Callbacks`, `Events`, `Services`, `Scheduler`, `State`, `AppManagement`, `Threading`, `Utility`, `PluginManagement`. No seam. | AD `appdaemon/appdaemon.py#L108-L165` |
| AppDaemon, apps and plugins | **Config picks the class** by import path (`getattr(mod_obj, class_name)`), manager constructs `app_class(self.AD, cfg)`; plugins `plugin_class(self.AD, name, cfg)`. | AD `appdaemon/app_management.py#L597-L601`, `appdaemon/plugin_management.py#L301` |
| mode `Service` | **Both are in the API; adopting is the primitive.** `add_dependency(service)` takes an already-built instance, reattaches its beacon (the tree/identity node) and appends to `_children`. The parent never names a child class. `on_init_dependencies()` lets a subclass return children lazily at first start. | MODE `mode/services.py#L614-L622`, `#L703-L705` |
| faust `App` | **Parent builds via overridable factory methods behind lazy settable properties.** `app.consumer` calls `self._new_consumer()` on first read, which asks the transport (class chosen from the broker URL, `transport.by_url`) to `create_consumer(..., beacon=self.beacon)`. A setter replaces it. Start order is an explicit list in `BootStrategy.server()` with comments ("Producer: always stop after Consumer"). | FAUST `faust/app/base.py#L1918-L1938`, `#L2063-L2090`, `#L268-L285` |

Verbatim, the faust shape (child class chosen by config, instance replaceable, parent passes its own identity node):

```python
@property
def consumer(self) -> ConsumerT:
    if self._consumer is None:
        self._consumer = self._new_consumer()
    return self._consumer

@consumer.setter
def consumer(self, consumer: ConsumerT) -> None:
    self._consumer = consumer
```

**Reading.** Nobody offers "substitute any internal child". The substitution points that exist are at one of two places: the *edge* a user or test cares about (NetDaemon's `IHaContext`; faust's consumer/producer; HA's entities, adopted from outside), or the *whole root* (AD test framework). Framework-internal services (HA's `EventBus`, AD's `Scheduler`) are built by class in the root with no seam, and tests run the real one. The one peer with a general adopt primitive is mode, and it exists there because services are composed by users, not because of tests.

## Q3: Constructor contract and the start hook

| Peer | Constructor may | Deferred to start/attach | Source |
|---|---|---|---|
| HA `Entity` | Nothing about `hass`: class attrs `hass: HomeAssistant = None  # type: ignore[assignment]`, `platform ... = None`. Assigned by the platform at adoption. | `async_added_to_hass` "Run when the entity has been added to hass... subscribe to events, register update listeners and fetch initial data." | HA `entity.py#L510-L518`, `#L1576-L1586` |
| HA `HomeAssistant` | Build pure in-memory children; set thread-local global in `__new__`; `loop = asyncio.get_running_loop()`. Does no I/O. | Config entries, auth, http set after construction; logging, config-dir work live in `bootstrap.py`, not the root ctor. | HA `core.py#L455-L480`, `bootstrap.py#L317`, `#L531` |
| NetDaemon app | Receive interfaces; subscribing to `IHaContext` streams is idiomatic and works because the scoped context is already built. | `IAsyncInitializable.InitializeAsync(cancellationToken)`: "Allows apps to initialize non-blocking async operations", called after construction by `ApplicationContext.InitializeAsync`. | ND `AppModel/NetDaemon.AppModel/Common/IAsyncInitializable.cs`, `ApplicationContext.cs#L29-L41` |
| AppDaemon | Root ctor: wire subsystems; `State.__init__` does filesystem work (`namespace_path.mkdir`) and `logging.register_ad(self)` registers the root with a global service. App base ctor: store `AD`, `config_model`, logger, lock. | `initialize()` (required; `NoInitializeMethod` otherwise); `AD.start()` starts threads/utility loop. | AD `appdaemon.py#L116-L129`, `state.py#L58-L72`, `adbase.py#L93-L115`, `app_management.py#L344-L352` |
| mode `Service` | Events, `_children = []`, exit stacks, `__post_init__()`. No children started, nothing registered globally. | `on_first_start`, then `on_start`, **then children start**, then `on_started`. `on_init` is marked "deprecated: use `__post_init__`". | MODE `services.py#L570-L590`, `#L829-L870` |

The hassette problem (owner's start hook uses a child that hasn't started) exists verbatim in mode: `_actually_start` runs `on_start()` first, then `for child in self._children: await child.maybe_start()`:

```python
await self.on_start()
...
for child in self._children:
    if child is not None:
        await child.maybe_start()
```

mode and faust handle it by making the child **usable before it starts**, not by reordering. faust's `App.on_start` reads `self.consumer.beacon` and `self.topics` before the consumer service has started; the lazy property builds it on first touch. HA does the same: `hass.bus` and `hass.states` exist and accept listeners from `HomeAssistant.__init__`, long before `async_start`. NetDaemon's per-app context is fully built before the app's constructor runs. In all four, "start" means connect, run, signal readiness. It does not mean "become usable".

Registration with shared services in constructors: HA does it only for the root (the `__new__` thread-local). Entities register in `add_to_platform_start`/`async_added_to_hass`, a sync adoption step then an async hook. AD registers the root in `logging.register_ad(self)` and accepts it (marked with the comment "needs to go last to reference the config object", i.e. a construction-order trap held by a comment, the same smell as hassette's "EventStreamService FIRST").

## Q4: One-step or two-step root, and where process-global context goes

| Peer | Answer | Source |
|---|---|---|
| HA | **One step for the core, then attributes assigned on the same object.** `hass = core.HomeAssistant(config_dir)`, then `hass.config_entries = config_entries.ConfigEntries(hass, config)` (bootstrap) and `hass.http = server` (http component). The class declares them non-optional with a placeholder: `http: HomeAssistantHTTP = None  # type: ignore[assignment]`, `config_entries: ConfigEntries = None  # type: ignore[assignment]`. Global set in `__new__`: `_hass.hass = hass`, a `threading.local`. | HA `core.py#L448-L462`, `bootstrap.py#L317`, `#L531`, `components/http/__init__.py#L281` |
| AppDaemon | One step; everything in `AppDaemon.__init__`; optional pieces guarded (`app_management` only if apps enabled; `http` is a class attr defaulting `None`, set by `register_http`). | AD `appdaemon.py#L100-L165`, `#L445-L447` |
| faust | One step; children lazy via properties, so there is no half-built window. Start order is a list, not a graph. | FAUST `base.py#L473-L535`, `#L268-L285` |
| NetDaemon | The root is the .NET host built in user `Program.cs` (`AddNetDaemonRuntime()`, `AddAppsFromAssembly(...)`); nothing of NetDaemon's own is a half-built object. | https://netdaemon.xyz/docs/user/app_model/ |

HA is the useful precedent for the "optional slots" problem: it keeps the half-built window and accepts the type lie, with a comment on `Entity.hass` saying why: "While not purely typed, it makes typehinting more useful for us and removes the need for constant None checks or asserts" (`entity.py#L510-L512`). Hassette's ~22 not-wired guards are the alternative choice, and nobody among the peers made it.

Where the global gets set: HA in `__new__` (so it exists before any child), and it is thread-local, so the last root built on a thread wins. HA says use `async_get_hass()` "where it's very cumbersome or downright impossible to pass `hass`"; its motivating case was voluptuous validators that cannot be handed `hass` (https://developers.home-assistant.io/blog/2022/08/24/globally_accessible_hass/). No peer sets process-global context in a start method; none treats startup side effects (logging, directories, startup scripts) as the root constructor's job.

## Q5: How peers' tests supply doubles

| Peer | Technique | Source |
|---|---|---|
| HA | **Real root, fake edges.** `async_test_home_assistant` runs `HomeAssistant(config_dir)`, assigns `hass.auth`, builds the real `ConfigEntries`, runs real registry setup with storage classes patched to `StoreWithoutWriteLoad`, then `hass.set_state(initial_state)`. Integration tests patch the integration's client class. It also monkey-patches three instance methods (`async_add_job`, `async_add_executor_job`, `async_create_task_internal`) so `Mock` targets complete inline. | HA `packages/pytest-homeassistant/pytest_homeassistant/common.py#L221-L360` |
| NetDaemon | **Interface mock.** Apps are plain classes: `new MyApp(mockHaContext.Object)`. The in-repo helper `HaContextMock : Mock<IHaContext>` pre-wires `StateAllChanges()` and `Events` to `Subject`s the test pushes into. Tests of the framework itself build a `ServiceCollection` and resolve the real `IAppModelContext`. | ND `src/HassModel/NetDaemon.HassModel.Tests/TestHelpers/HassClient/HaContextMock.cs`, `AppModel/NetDaemon.AppModel.Tests/AppFactories/ClassAppFactoryTests.cs#L10-L30` |
| AppDaemon (own tests) | Real `AppDaemon(...)` built in `tests/conftest.py`; small unit tests use bare `MagicMock(spec=HassPlugin)` as `self`. | AD `tests/conftest.py#L54`, `tests/unit/test_call_ws.py#L36` |
| AppDaemon (third-party helper) | **Hand-written stub root plus patching the base class.** `MockAppDaemon` is a few attributes (`tz`, `sched = MockScheduler(self)`, `main_thread_id`); `Hass.__init__` is replaced with `_hass_init_mock(self, _ad, config_model, *_args)` that sets `self.AD = AD` and skips the real constructor; many Hass API methods (`log`, `run_in`, `run_once`, `run_daily`, ...) are patched one by one; the fixture then does `automation = automation_class(mock_ad, mock_config); automation.initialize()`. Has version-compat branches because the real constructor's shape moved. | ADT `appdaemontestframework/automation_fixture.py#L14-L34`, `hass_mocks.py#L126-L141`, `appdaemon_mock/appdaemon.py` |
| faust | **Real root, settable edges.** The `app` fixture is `faust.App("testid", **kwargs)` then `instance.producer = Mock(name="producer", autospec=Producer, maybe_start=AsyncMock(), start=AsyncMock(), send=AsyncMock())`. Individual tests also assign `app.consumer = Mock()`. | FAUST `tests/unit/conftest.py#L13-L27`, `tests/unit/tables/test_recovery.py#L97` |
| mode | Not checked (no test helper for building a partial tree found). Unverified. | - |

The two approaches that got the most use in the wild are the cheap ones: HA and faust build the real root and replace the I/O leaves; the AD helper had to replace the root and the base-class constructor because no leaf seam exists, and it carries a compat shim per AD release for that.

## Limitations the peers accept instead of building machinery

- **HA** keeps `= None  # type: ignore` placeholders for late-attached parts rather than `X | None` guards or a two-phase type. It keeps a global accessor, documented as a last resort, rather than threading `hass` into every validator. Tests run the whole real root; there is no mock `hass`.
- **HA** keeps stringly `hass.data`, then (April 2024) added `entry.runtime_data` and typed `HassKey`s: the fix was a typed per-owner slot, not a container (https://developers.home-assistant.io/blog/2024/04/30/store-runtime-data-inside-config-entry/).
- **AppDaemon** accepts a god-object root (`self.AD.<x>` everywhere, constructors that touch the filesystem and register the root). Consequence: testing needs a replacement root, supplied by a third party.
- **faust/mode** accept ordering as an explicit list with comments, not a graph, and let a child be touched before it starts. The user-facing seam is a settable property, not a factory registry.
- **NetDaemon** accepts hand-building when a cycle exists (`HaRegistry`) instead of loosening the container.

## What changed over time

- **HA, 2022:** added `async_get_hass()` after years of "pass `hass`". Stated reason: validators can't receive it. Still labeled a last resort.
- **HA, 2024:** `entry.runtime_data` replaced `hass.data[DOMAIN]` for per-integration objects. Stated reasons: tracking was hard, manual cleanup after unload, no type-checking.
- **mode:** `on_init` is marked deprecated in favor of `__post_init__` in the source. Reason not stated in source; unverified.
- **NetDaemon v3 rewrite:** I confirmed the current model (constructor injection through the .NET container, per-app scope, `IAsyncInitializable`; architecture page: "NetDaemon utilize dependency injection through constructor injection a lot"). The reason the older base-class model was replaced is **unverified**: neither the docs nor the pages I fetched state it.
- **AppDaemon:** the app constructor changed to `(ad, config_model)` and the test helper carries branches for it ("Create mock AppDaemon and AppConfig for new Appdaemon version"). The maintainers' reason is unverified.

## Anti-patterns seen

- **A construction-order trap held by a comment.** AD's `register_ad(self)  # needs to go last`; hassette's "EventStreamService FIRST". Constructor arguments make the order structural (NetDaemon gets it from the container).
- **Replacing the constructor to test.** `Hass.__init__` patched to a stub, plus per-method patches. It works, and breaks per release.
- **Instance-method monkey-patching of the root** (HA's `hass.async_add_job = ...`), tolerated only because HA owns the test helper.
- **Hand-built cycles** (`HaRegistry`): a sign the parent and child should not each need the other at construction.
- **Late-attached parts typed as non-optional** (HA `http`). Fine in HA because a documented bootstrap order makes it true; it is a lie anywhere an uninitialized root escapes to callers.

## Relevance to hassette

Q2 Children.
- **Recommendation: keep `add_child(cls, **kw)` for framework-internal children; add an adopt primitive; do not add class-keyed overrides for every service.** Peers (HA `EventBus`, AD `Scheduler`, faust internals) build internals by class with no seam, and test with the real class. Split `add_child` into construct + `adopt_child(instance)`: the owner-identity part (parent link, `children` list, logger name, owner id, telemetry tier) is the adoption, and mode's `add_dependency` and HA's `add_to_platform_start` both do exactly that as a separate step.
- **Substitute at the edges a user or test sees.** `App` already has this in `AppComponents`. Generalize by letting a parent's constructor take a built child (faust's settable property is the lightest form), not a factory registry. NetDaemon's `IHaContext` is the analog of `Bus`/`Scheduler`/`Api` as seen from an app: tests double the surface the app uses, not `BusService`.
- Accept as a limitation: internal services (`BusService`, `SchedulerService`, `StateProxy`) stay unreplaceable by class; tests supply doubles one level below (Q5).

Q3 Constructor contract.
- **Recommendation: constructor assigns dependencies and builds in-memory children only. No registration with shared services, no I/O, no config-driven branching beyond reading values already given.** HA entity, mode `Service`, and NetDaemon apps all do this.
- **A resource must be usable from construction; `on_initialize` means "connect and signal ready"**. That is how HA's `bus`, faust's lazy `consumer`, and NetDaemon's scoped context get around "the owner's hook runs before the child starts". Do not reorder `_initialize_body` to start children first: mode has the same order and kept it.
- **Move global registration to the adoption step, not to `on_initialize`.** `Bus`/`Scheduler` removal callbacks (#4875) must exist before the owner's hook subscribes, so `on_initialize` is too late (the Bus problem). A synchronous `attach` called from `add_child`/`adopt_child` after construction, before any hook, matches HA's `add_to_platform_start` and fixes #4875 without changing hook order. Verify before committing to it: `RecordingBus`-style doubles must tolerate a no-op attach.
- Accept: the task bucket and logger are built in `Resource.__init__` (HA's entity and mode `Service` build their own events and loggers in `__init__` too); the `_default_task_bucket_factory` class global is the part no peer has an analog for, and should become a constructor argument or be derived from `parent`.

Q4 Hassette construction.
- **Recommendation: one step.** `Hassette(config, ...)` builds the full tree; fold `wire_services()` into it (or into a `bootstrap(config)` function that returns the root, as HA's bootstrap does) so the `X | None` slots and the ~22 not-wired guards go away. HA is the only peer that keeps a half-built window and it pays with `# type: ignore` placeholders; AD and faust have none.
- **Build order comes from constructor arguments, not from a second graph.** NetDaemon derives it from constructor types; faust writes start order as a list. No peer derives construction order from a declared dependency graph. Hassette already derives start order from `depends_on` waves; keep that, and let construction order fall out of "service B takes service A as an argument".
- **Process-wide side effects stay out of the root constructor.** HA's bootstrap owns logging and config-dir work; `HomeAssistant.__init__` does none. `run_startup_tasks` and `enable_basic_logging` belong in the caller/bootstrap.
- **Context globals: set them where HA does, at construction (HA uses `__new__`), so children built in the constructor see them.** This depends on the CLAUDE.md rule that one live `Hassette` exists per process; HA's thread-local "last built wins" is the same trade. If the tree is built from arguments (Q1), few resources should read the global at all, which is the real reduction.

Q5 What tests get.
- **Recommendation: build the real `Hassette` in one step with test config and substituted leaves; no partial root.** HA and faust do this; the AD helper shows the cost of the alternative. The leaves are the I/O services (websocket, database, clock, sync executor), passed as constructor arguments or keyword overrides on the bootstrap function.
- This makes #2715's four options one: "an injection seam" becomes ordinary constructor arguments on the leaf services, the harness stops writing `hassette._<slot>` 61 times, and `make_app` builds an `App` against that real root (or against a narrow interface, as NetDaemon does with `IHaContext`).
- Accept: tests that need `BusService` itself doubled are not supported; they use the real one over a fake event stream, as HA tests use the real `EventBus`.

Unverified or not checked: NetDaemon's and AppDaemon's reasons for their rewrites; mode's own test tooling; whether aiohttp/Textual would add anything the four peers do not (not read, scope was depth on the four).
