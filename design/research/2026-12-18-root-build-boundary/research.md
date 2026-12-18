---
topic: "boundary between a framework root's constructor and its caller: where process-wide context globals, startup work and test substitution live"
date: 2026-12-18
status: Draft
---

# Prior Art: The Root Build Boundary

Extends `design/research/2026-12-18-resource-construction-peers/research.md` (read first; its Q4/Q5 are not repeated). Sources are shallow clones at these commits; links are permalinks.

- HA = https://github.com/home-assistant/core/blob/4df7e0b6a2644bfd2e27782658ce03d0a9e199ba/
- PHACC = https://github.com/MatthewFlamm/pytest-homeassistant-custom-component/blob/a5d0326f2bff12642358a2296807c7dd8067cdbc/
- FLASK = https://github.com/pallets/flask/blob/49943b5a94413a530761350f04e896f76e8d620e/
- AD = https://github.com/AppDaemon/appdaemon/blob/67e68147c0dc99c30279366993ffeba10db490da/
- ND = https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/
- FAUST = https://github.com/faust-streaming/faust/blob/fbe3bd23962fe381762ed9ffe46df1fbe222dc14/
- MODE = https://github.com/faust-streaming/mode/blob/5ec3cd4a23b4c125b928c26bed54f25d24bdaedb/

## The Problem

Moving process-wide work out of `Hassette.__init__` (and folding `wire_services()` into construction) raises three coupled questions:

1. **Globals.** `set_global_hassette` raises if a different instance is set, and returns a `Token` the harness must keep to reset at teardown. A constructor cannot return that token, and a construction that fails after setting a global leaves it set.
2. **Startup work.** dotenv loading, manifest validation, the app precheck and basic logging sit in `Hassette.__init__`/`wire_services` today (`core/core.py:103-198`, `core/startup_tasks.py`). Moved to the entry point (`create_core`, `server.py:195`), a bare `Hassette(config)` silently skips them.
3. **Test substitution.** The harness replaces about eight non-I/O internals, through stub executors, a mocked command executor, harness subclasses of three services, and a `HarnessHassette` root subclass.

## How We Do It Today

- `context.py`: three ContextVars (`HASSETTE_INSTANCE`, `HASSETTE_CONFIG`, `HASSETTE_SET_LOCATION`). `set_global_hassette` raises `RuntimeError` for a second instance; `set_global_hassette_config` raises if set. `wire_services` sets both, then calls `run_startup_tasks`.
- `Hassette.__init__` calls `enable_basic_logging(...)` (so building a root reconfigures the process logger), builds the sync executor and task bucket.
- `create_core` = `require_token`, `ensure_directories`, `Hassette(config)`, `wire_services()`.
- `HassetteHarness.__init__` builds `HarnessHassette`, restores `propagate=True` after the ctor's logging call, sets the instance global itself and keeps the token; `_restore_context_and_loop` resets it and suppresses `ValueError` from cross-Context resets (`testing/_harness.py:106-124`, `:596-616`). It never sets the config global.

## Patterns Found

### P1. Constructor writes the global; test fixture wipes it (HA)

**Used by:** Home Assistant, pytest-homeassistant-custom-component.
**How it works:** `_Hass(threading.local)` holds `hass`; `HomeAssistant.__new__` sets it (HA `homeassistant/core.py#L301-L307`, `#L455-L459`). Nothing guards a second root: the last one built on the thread wins. Tests build a fresh root per test and an autouse fixture `reset_globals` clears the thread-local with `ha._hass.__dict__.clear()` afterwards (PHACC `plugins.py#L514-L519`).
**Strengths:** the global exists before any child is built; no token to carry; constructor still returns the object.
**Weaknesses:** silent last-wins; correctness of the whole suite depends on one fixture.
**Example:** `async_test_home_assistant` just calls `HomeAssistant(config_dir)` (PHACC `common.py#L222-L232`).
**Read:** fully.

### P2. The context object owns its own token (Flask)

**Used by:** Flask.
**How it works:** `Flask(__name__)` sets nothing global. The ContextVar `_cv_app` is set only by `AppContext.push()`, which stores the token on the context (`self._cv_token = _cv_app.set(self)`); `pop()` raises unless this context is the active one, then `_cv_app.reset(self._cv_token)`. Push is re-entrant (a push count), and `with app.app_context():` wraps both (FLASK `src/flask/ctx.py#L331`, `#L416-L434`, `#L446-L500`, `#L506-L516`; `app.py#L1542`).
**Strengths:** set and reset live in one object, so a test or a failed build cannot forget the token; different apps can nest.
**Weaknesses:** a second concept (the context). Flask's global is per-request, hassette's is per-process, so the analogy is partial.
**Read:** fully.

### P3. A named bootstrap builds the root; the bare constructor is a building block (HA, AppDaemon, faust/mode, Flask)

**Used by:** all four peers. None enforces it.
**How it works:**
- HA: `async_setup_hass` has an inner `create_hass()` that builds `HomeAssistant(config_dir)`, then `loader.async_setup`, logging, `safe_mode`/`skip_pip` flags (HA `homeassistant/bootstrap.py#L310-L335`). `async_from_config_dict` assigns `hass.config_entries` and sets up components (`#L521-L531`). The constructor does none of this. It does call `asyncio.get_running_loop()`.
- AppDaemon: `ADMain` parses args, resolves the config file, builds `Logging` (`setup_logging`), then constructs `AppDaemon(self.logging, loop, self.model.appdaemon, ...)`; `AD.start()` is separate (AD `appdaemon/__main__.py#L416-L433`, `#L470-L476`; `appdaemon.py#L108-L121`). Logging is a constructor *argument*.
- faust: `faust.App(...)` builds the object; logging is `mode.Worker._setup_logging` (MODE `mode/worker.py#L172-L200`).
- Flask: `create_app()` is the documented build path; `Flask(__name__)` is bare; dotenv loading is in the CLI (`cli.py#L698`, FLASK).
**Strengths:** constructors stay free of process-wide effects, so tests and embedders can build several.
**Weaknesses:** a bare constructor is valid but incomplete. The peers accept that: HA's own test helper skips the bootstrap (and with it the logging setup), and AppDaemon's tests call `AppDaemon(...)` directly (AD `tests/conftest.py#L50-L65`). No peer adds a "did you run bootstrap" flag or guard.
**Read:** fully.

### P4. Real root; substitute at a seam the framework already has

**Used by:** NetDaemon, faust, HA, AppDaemon (own tests).
**How it works:**
- NetDaemon: the tests use the real host builder defaults, then `ConfigureServices(... AddSingleton(haRunner.Object))` replaces the I/O leaf. Last registration wins (ND `src/Runtime/NetDaemon.Runtime.Tests/Integration/TestRuntime.cs#L16-L24`).
- faust: `faust.App("testid")`, then property setters: `instance.producer = Mock(...)` (FAUST `tests/unit/conftest.py#L13-L27`). The seam is a lazy property backed by an overridable `_new_consumer()`.
- HA: real root, then assign attributes (`hass.auth`, `hass.config_entries`) and patch storage classes and three instance methods (PHACC `common.py#L222-L330`).
- AppDaemon: constructor arguments for the pieces its bootstrap makes (`logging`, `loop`, config), nothing for internal subsystems.
**Strengths:** cheap, and the real wiring stays under test.
**Weaknesses:** no peer offers a general "replace any internal service" seam. What each substitutes are edges (transport, I/O client, storage, logging). The set is small in every case.
**Read:** fully.

## Anti-Patterns

- **Last-wins global with a test-only cure** (P1). Works for HA because one autouse fixture covers every test; a library with several test entry points would leak.
- **Order trap held by a comment:** AD's `register_ad(self)  # needs to go last` (AD `appdaemon.py#L121`), the same shape as hassette's "EventStreamService FIRST".

## Relevance to hassette

### (1) Context globals

**Recommendation: the constructor writes no globals, and one context manager owns set and reset, as Flask's `AppContext` does.** Proposed fix (a) is right; make it concrete:

- A `contextmanager` (name open) that sets the config global, builds, sets the instance global, yields the core, and resets both tokens in a `finally`. `create_core` becomes that, and `run` becomes `with <it>(config) as core: await serve(core)`. The harness uses the same manager, so it stops holding a token field and drops the `ValueError`-suppressing reset code. A failed build resets automatically, which closes the leak you named.
- Keep the raise-on-different-instance guard. No peer has it; HA and Flask allow a second root. Hassette's rule (one live `Hassette` per process, `CLAUDE.md`) justifies it, and it turned a silent test-order bug into a loud one. Accept that it is stricter than the peers. HA's alternative is a wipe-everything autouse fixture, which hassette's harness already does better.
- **Check before committing:** children are built in `wire_services()` after the instance global is set today. If you fold `wire_services` into construction, children built in the constructor would read the global before the manager sets it. HA solves this by setting in `__new__`; Flask by never needing the global during build. Verify no resource constructor calls `get_hassette()` (`Resource.__init__` takes `hassette` explicitly); if one does, keep construction and `wire_services()` as two calls inside the manager, with the instance set between them.

### (2) Startup work

**Recommendation: yes to (b). `create_core` (or its renamed public form) is the one supported build path; bare `Hassette(config)` is a building block, documented as such, with no guard.**

- Every peer works this way (P3). None checks that bootstrap ran, and none treats a bare constructor as an error. Don't add a `startup_tasks_ran` flag.
- Put dotenv loading, `set_validated_app_manifests`, the precheck and logging in `create_core`. HA keeps logging in bootstrap, Flask keeps dotenv in the CLI.
- Take the stream handler (or a built logging object) as a constructor argument, as AppDaemon does with `Logging`. The ctor stops reconfiguring the process logger, so the harness's "restore `propagate=True`" line goes away.
- Order matters: dotenv loading must precede `HassetteConfig` reads that depend on the environment. Since `HassetteConfig` is built before the root, check whether any env-dependent default is read at config construction; if so the dotenv step belongs before the config is built, not in `create_core`. Not verified here.
- Harness: it already calls `config.set_validated_app_manifests()` itself; it calls the pieces it wants (no precheck, no dotenv) instead of `create_core`, as HA's helper skips its bootstrap.

### (3) Test substitution

**Recommendation: (c) is acceptable but keep it small. Factory methods only for the services the harness already replaces with a subclass, overridden on `HarnessHassette`. Do not build an overrides mapping.**

- Closest precedent: faust's `_new_consumer()` behind a settable property. Its scope is the transport edge, not every service. NetDaemon's re-registration is the mapping form, but it comes free from the DI container.
- Hassette already has `HarnessHassette` overriding three methods; factory methods extend that seam. For the harness's service subclasses (event stream, integration, state proxy), a factory method per class replaces `hassette._<slot>` writes after the fact. Typed returns keep pyright usable.
- The stub executors and mocked command executor are leaves; they can be constructor/factory arguments or post-build assignment (HA's `hass.auth = ...`). Don't make a general seam for them.
- Accept: patching stays for the odd double (HA patches three instance methods and storage classes). No peer has solved "replace anything".

### Where peers accept a limitation (summary)

| Concern | Peer accepts |
|---|---|
| Second root | HA: last wins, test fixture wipes. Flask: nests. Only hassette raises. |
| Bare constructor | HA/AD/Flask/faust: valid but incomplete; tests use it; no guard. |
| Substitution | HA/faust/ND: edges only; internals run for real. AD: bare ctor args. |

## Unverified

- Whether any `Resource.__init__` reads `get_hassette()` (decides the (1) caveat).
- Whether `HassetteConfig` construction reads env vars that dotenv loading must precede.
- NetDaemon's and AppDaemon's reasons for their layouts; mode's own tests.
- Starlette lifespan and other frameworks not read.
