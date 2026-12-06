---
proposal: "Prior-art comparison for #4648: how peer frameworks attribute tasks (explicit and implicit) to the user's app, which failure criterion they use, what they do with work created during teardown, and whether a raising teardown hook counts as a successful stop. Decides between option A (owner set at user-code entry points plus one failure sink), B (stated owner scopes) and C (minimal fix) from design/research/2026-12-05-task-ownership-failure-map/research.md."
date: 2026-12-05
status: Draft
flexibility: Exploring
motivation: "Decide whether #4648 is a build-altitude sketch (option A) or a milestone-altitude one (option B), and which failure criterion and teardown policy peers support."
constraints: "Pre-v1, clean breaks fine. Python 3.11+ (asyncio; anyio already a dependency). Framework with external callers."
non-goals: "Designing the fix; the AppTestHarness API."
depth: deep
---

# Prior Art: Task Ownership and Failure Attribution (question 5 of the #4648 map)

**Initiated by**: the ten questions at the end of `design/research/2026-12-05-task-ownership-failure-map/research.md`.

This brief adds only what the four earlier briefs don't cover. The harness side (loop-handler collection, reading once after shutdown, `verify_cleanup`, per-test opt-outs) is in `design/research/2026-12-05-task-failure-surfacing-in-test-harnesses/prior-art.md`. It is cited here as **[TH]** and not repeated. **[LO]** is `design/research/2026-10-18-lifecycle-outcomes/prior-art.md`, **[AT]** is `design/research/2026-05-01-async-task-management/research.md` and **[HF]** is `design/research/2026-12-04-harness-failure-surfacing/research.md`.

## Bottom line

- **No peer attributes implicit tasks to an app or integration.** "Implicit" here means raw `create_task`, `gather`, or tasks a library spawns. No peer cancels them when the app unloads, and no peer counts their failures against the app. Home Assistant (HA), AppDaemon, NetDaemon, pyscript and Textual track only tasks created through an owner object the user names: `entry.async_create_task`, `self.create_task`, a DI-scoped tracker, `run_worker`. Implicit tasks fall through to a process-wide loop exception handler (HA, AppDaemon) or to nothing at all (NetDaemon, Textual, pyscript). HA then attributes the logged error to an integration after the fact, by matching file paths in the traceback (`system_log._figure_out_source`). Nurseries don't own implicit tasks either: anyio's asyncio backend calls them "unmanaged" tasks and leaves them alone. So the deciding question has a third answer. Peers favour neither A nor B for implicit tasks. They don't attribute them, and they catch only unretrieved exceptions. Hassette's inheritance through the task factory already does more than any peer.
- **Two peers infer ownership from ambient context at creation time, and both warn against it.** HA's `config_entries.current_entry` ContextVar is set during entry setup. HA uses it only to tie HTTP sessions and coordinators to the entry, never to own tasks. HA is now deprecating even that use in favour of passing the entry explicitly (PR #138161: "We should avoid relying on ContextVar"; logged as ERROR for core integrations). Sentry's asyncio task factory wraps every task and reports every exception that escapes it. That is hassette's `_done` criterion, and it draws the same complaint: "sentry captures the exception as uncaught even if it's explicitly caught by the awaiting caller" (getsentry/support#64, never answered).
- **The failure criterion splits on who owns the task, and the peers agree.** An owner that spawned a task itself sees every exception that task raises. That is how `asyncio.TaskGroup`, anyio, trio, NetDaemon's `BackgroundTaskTracker` and Textual's workers behave. TaskGroup counts a child's exception even if someone else awaited and handled it. Implicit tasks count only if their exception goes unretrieved, reported through the loop handler (HA, AppDaemon, anyio's test runner). Registries that rely on the loop handler never call `.exception()` in their done callback; HA's and AppDaemon's only remove the task from a set. Hassette's `_done` applies the owner criterion to tasks it captured implicitly. No peer does that except Sentry.
- **App frameworks accept work created during teardown and wait for it, up to a time limit. Only structured-concurrency libraries refuse it.** HA keeps tracking tasks created while it is stopping ("Only tasks created after this point will be waited for"). AppDaemon notes that "Subsystems are able to create tasks during their stop methods" and waits 3 s. NetDaemon's tracker loops "incase new tasks are added while we are waiting" (5 s). Trio, anyio and TaskGroup raise `RuntimeError`. #1947 is the refusal behaviour applied to a fallback bucket that user code never chose.
- **Peers disagree on whether a raising teardown hook is a successful stop.** HA, the closest peer, puts the entry in `FAILED_UNLOAD`, which can't be recovered: reload is refused until HA restarts. Textual exits with code 1. AppDaemon (`stop_app` returns `True`, state `terminated`) and NetDaemon (state `Disabled`) log the error and report the app as stopped, as hassette's #23 does.
- **The evidence supports A, with two pieces taken from elsewhere.** Every per-app owner object the peers use (ConfigEntry, NetDaemon's `ApplicationContext` + DI scope, AppDaemon's per-app futures, Textual's node workers) is a registry that cancels its tasks on unload and waits a bounded time. None is a nursery. `TaskBucket` is already that registry. Option B's distinguishing parts are a non-Resource scope, ambient context set only on scope entry, and an explicit unowned policy, and no peer shows a need for them. Take A, plus the split failure criterion (owner-spawned: count every exception; implicit: unretrieved only), plus accept-and-bound for work created during teardown. That stays at build altitude.

## Source key

Each file:line citation points at the shallow clone made on 2026-12-05. Permalink bases:

| Short | Repo @ commit | Permalink base |
|---|---|---|
| HA | home-assistant/core @ `c59afd27` | `https://github.com/home-assistant/core/blob/c59afd2716e0e0db8f0239afd2b58efa0409a811/` |
| AD | AppDaemon/appdaemon @ `49c7027b` | `https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/` |
| PS | custom-components/pyscript @ `937e05b0` | `https://github.com/custom-components/pyscript/blob/937e05b0def7fb0b76ead80d3b118319bb8e1ca7/` |
| ND | net-daemon/netdaemon @ `78e3d3e4` | `https://github.com/net-daemon/netdaemon/blob/78e3d3e4c38223a82c49dd10b1370a7802c43015/` |
| TX | Textualize/textual @ `5e5b7ef5` | `https://github.com/Textualize/textual/blob/5e5b7ef58b8c5572c13a3ff9027d756623661495/` |
| TR | python-trio/trio @ `b6aea0f6` | `https://github.com/python-trio/trio/blob/b6aea0f6e5bd4994b1ffb4eb0dc851189f9bdfbd/` |
| AN | agronholm/anyio @ `f94ec6b1` | `https://github.com/agronholm/anyio/blob/f94ec6b176929a5b3e4e5cc85cc394e62ba5d700/` |
| SE | getsentry/sentry-python @ `20004c62` | `https://github.com/getsentry/sentry-python/blob/20004c628238563206c0ae36fb0114bec57999b0/` |
| PY | CPython stdlib, local 3.11.15 and 3.14.5 | `https://github.com/python/cpython/blob/3.11/Lib/asyncio/` |

Append `<path>#L<a>-L<b>`. For example, HA `homeassistant/config_entries.py:1556-1604` is `https://github.com/home-assistant/core/blob/c59afd2716e0e0db8f0239afd2b58efa0409a811/homeassistant/config_entries.py#L1556-L1604`.

## Answers to the ten questions

### Q1. Implicit tasks in user callbacks: attributed to the app, and how?

**Answer: no peer attributes them. Owned tasks are always created through an owner object the user names.**

| Peer | Explicit owner API | Raw `create_task` / `gather` / library task inside user code |
|---|---|---|
| HA | `entry.async_create_task` / `entry.async_create_background_task` add the task to `entry._tasks` / `_background_tasks` (HA `config_entries.py:1556-1604`). The contributor docs say "In an integration, use the methods on the config entry, so the task is tied to the life of the entry" (contributors.home-assistant.io/core/internals/asyncio). Entry tasks arrived in PR #88265/#88335 because "most of the use cases… [don't] handle unload by themself" | Not tracked by the entry or by `hass._tasks`. An unretrieved exception reaches the loop handler `_async_loop_exception_handler` (HA `runner.py:183-240`), which logs "Error doing job" on the `homeassistant` logger. That handler reads `context.get("task")`, but for a never-retrieved exception CPython puts the task under `"future"` (PY `futures.py:94-105`), so HA logs `task: None` (Inferred from both sources). Attribution happens afterwards, in `system_log`: `_figure_out_source` walks the traceback for the last frame under the HA or config dir (HA `components/system_log/__init__.py:52-117`) |
| HA `current_entry` | ContextVar set for the duration of `ConfigEntry.async_setup` (HA `config_entries.py:745-760`, declared `:1607-1609`), and in `entity_platform.async_setup_entry` (HA `helpers/entity_platform.py:457-461`). Tasks created during setup inherit it through context copy | Read in only three places: aiohttp and httpx session cleanup register `entry.async_on_unload` (HA `helpers/aiohttp_client.py:410-414`, `httpx_client.py:187-191`), and `DataUpdateCoordinator` defaults its entry (HA `helpers/update_coordinator.py:144-157`). **Never used to own or attribute tasks.** That coordinator default now logs `report_usage("relies on ContextVar, but should pass the config entry explicitly")`, at ERROR for core integrations and ignored for custom ones (PR #138161, merged 2025-07-16; rationale in #127980: "We should avoid relying on ContextVar, and should be passing the entry explicitely", against frenck's objection "the context actually just worked") |
| AppDaemon | Per-app registry `Futures.futures: dict[app_name, list[Future]]` (AD `appdaemon/futures.py:13-53`). Filled by `ADAPI.create_task` (AD `adapi.py:3652-3728`), by `sync_decorator` for every async API call made from the loop thread (AD `utils/threading.py:78-108`, `ad.futures.add_future(self.name, task)`), and by the dispatcher for async callbacks (AD `threads.py:907-910`). Ownership comes from `self.name`, the receiver, not from context | Not registered. The loop handler logs "Unhandled exception in {task.get_name()}" on the bare `Error` logger, not `Error.<app>` (AD `exceptions.py:46-56`). There is no app attribution. No ContextVar in the codebase (grep) |
| pyscript | `task.create` runs the function in a new `AstEval` named `<global_ctx>.<func>` and logs failures through that context's logger (PS `task_functions.py:25-55`, `eval.py:2717-2722, 2758-2769`). All pyscript tasks go into one global set `Function.our_tasks` (PS `function.py:38, 433-470`), not a per-script set | Pyscript interprets user code itself, so its "scope" is the interpreter context object. Native library tasks are not attributed (no ContextVar, grep). Reload doesn't cancel running tasks: `GlobalContext.stop()` only stops decorator managers (PS `global_ctx.py:91-97`), consistent with [LO] Pattern 4 |
| NetDaemon (C#) | Per-app DI scope: `ApplicationContext` creates an `IServiceScope` "for all objects we create for this app" plus a `CancellationTokenSource` (ND `AppModel/.../ApplicationContext.cs:13-24`). `BackgroundTaskTracker` is registered `AddScoped` (ND `HassModel/DependencyInjectionSetup.cs:34-35`) and tracks framework-started fire-and-forget calls such as `CallService` and `SendEvent` (ND `AppScopedHaContextProvider.cs:77, 104`) | `Task.Run` in user code isn't tracked. There is no `AsyncLocal` attribution and no `TaskScheduler.UnobservedTaskException` handler (grep). User code is expected to honour the `CancellationToken` passed to `InitializeAsync` |
| Textual | `run_worker` and `@work` bind the worker to `self`, the node (TX `dom.py:526-541`). `Widget._on_unmount` calls `workers.cancel_node(self)` (TX `widget.py:4849-4851`, `worker_manager.py:158-171`) | Not tracked; Textual installs no loop exception handler (grep). Each message pump runs its handlers under `active_message_pump = self` (TX `message_pump.py:562-566, 620-629`), so implicit tasks inherit the node. **Textual uses that only for `Message._sender` (TX `message.py:52`) and reactive binding, never for task ownership.** This is the closest analogue to hassette's inheritance: an ambient owner set at user-code entry and inherited by implicit work, attributing messages rather than tasks |
| Sentry | n/a | Installs a task factory that wraps every task's coroutine in `isolation_scope()` inherited from the creator, and calls `capture_exception` with `handled: False` on any exception that escapes, then re-raises it (SE `sentry_sdk/integrations/asyncio.py:120-208`). This is the one peer with hassette's exact shape, and it reports handled exceptions as unhandled (getsentry/support#64) |
| trio / anyio / TaskGroup | Nursery / task group | Not owned. anyio keeps per-task ownership in a module-level `WeakKeyDictionary[Task, TaskState]`, filled only by `TaskGroup._spawn` (AN `_backends/_asyncio.py:561-574, 697-797`). A raw asyncio task has no entry, and the code handles it as "an unmanaged task (no _task_states entry)" (`:835-842`). Entering a `CancelScope` from one creates a state lazily (`:238-251`), but its own children stay unmanaged |

### Q2. Framework-run user callbacks: user's scope or framework's?

**Answer: the callback body runs under the owner where the dispatcher knows it. Filters and predicates run inline in framework dispatch. Where a peer has user error handlers, they run inline with the failing callback, never as a separate framework-owned task.**

- **HA.** Event filters run inline in `EventBus._async_fire` and fail as "Error in event filter" on core's logger (HA `core.py:1725-1732`). Coroutine listeners become tasks in `hass._tasks` (HA `core.py:796-835`), which belongs to the framework, not the entry. Unloading an entry unsubscribes the listener but doesn't cancel a callback already running. State-tracking helpers log "Error while dispatching event" on `homeassistant.helpers.event` (HA `helpers/event.py:225-241`). HA has no user error-handler concept.
- **AppDaemon.** Async callbacks become app-owned tasks: `add_future(name, ensure_future(async_worker))` (AD `threads.py:907-910`). They are cancelled at terminate and fail on `Error.<app>` (`threads.py:918-1003`). User-defined constraints (`check_constraint` calls the app's method) run inline in `dispatch_worker` (AD `threads.py:639-647, 841-893`), inside a framework-owned task.
- **pyscript.** Trigger dispatch and the call run in global-set tasks but log through the function's own logger (PS `decorator.py:300-347`, `self.logger = self.eval_func.logger` at `:241`).
- **NetDaemon.** `SubscribeSafe`/`SubscribeAsync` call the user's `onError` inline in the same pipeline step (ND `HassModel/ObservableExtensions.cs:94-145`). The subscription belongs to the app's scope and is disposed with it. When an `onError` is given, it *replaces* the log line, so the error handler is treated as recovery, not notification. That differs from hassette and Starlette ([HF]).
- **Textual.** Handlers run on the node's own message-pump task, which is the owner by construction. A raise goes to `app._handle_exception` (TX `message_pump.py:660-670`).
- **trio/anyio/TaskGroup.** The owner handles errors itself with `except*` around the group.

No peer runs a user error handler in a framework service's task, as hassette's `CommandExecutor` does (`command_executor.py:502, 546`) [no source found for that pattern]. This supports moving error handlers into the app's bucket. Peers don't settle whether a handler should outlive the app; NetDaemon's are disposed with it.

### Q3. Lifecycle hooks: owner context around setup/teardown?

**Answer: peers name the owner object explicitly for tasks created during setup. None sets an ambient owner context that captures implicit tasks for lifetime purposes.**

- **HA `async_setup_entry`.** Runs with `current_entry` set (Q1), but tasks it creates belong to the entry only through `entry.async_create_*`. At unload (HA `config_entries.py:1384-1408`), on_unload callbacks run (coroutines become entry tasks), background tasks are cancelled, and normal and background tasks are awaited for up to 10 s, with a warning per straggler. Raw tasks created in setup survive unload. They are caught only by `verify_cleanup` in tests ([TH] P4) and cancelled at loop close in production.
- **AppDaemon `initialize`/`terminate`.** Run from `app_management` tasks (AD `app_management.py:341-363, 365-417`). Futures registered under the app name are cancelled in `terminate_app`'s `finally`, *after* `terminate()` returns (`:402`).
- **Textual `on_mount`/`on_unmount`.** Run on the widget's own pump task (TX `message_pump.py:595-610`). Workers bound to the node are cancelled in `_on_unmount`; raw tasks are not.
- **NetDaemon.** `ApplicationContext.DisposeAsync` cancels the app's `CancellationTokenSource` *first*, then disposes the app instance, then the DI scope, which waits up to 5 s for the background tracker (ND `ApplicationContext.cs:43-62`, `BackgroundTaskTracker.cs:45-60`). Reading the code: if the app's `DisposeAsync` throws, the scope is never disposed, because the throw happens before the scope disposal (Inferred).

The ordering differs from hassette's. AppDaemon and NetDaemon cancel the app's owned work *after* (AppDaemon) or *before* (NetDaemon's token) the user teardown hook. Hassette's bucket stage runs after the hooks, as AppDaemon's does. Peers don't agree on whether a hook may still use its owned tasks; AppDaemon's order allows it.

### Q4. Failure criterion

**Answer: no peer counts a retrieved exception of an *implicit* task as a failure. Owners count every exception of tasks they spawned themselves.**

- **Implicit tasks: unretrieved only.** HA's and AppDaemon's production loop handlers fire only from `Future.__del__` for a never-retrieved exception (PY `futures.py:94-105`), or from `Runner` shutdown ([TH] source 7). A `gather(return_exceptions=True)` child or a 3.11 `wait_for` inner task has been retrieved by its awaiter and never reaches the handler. That is Inferred from stdlib semantics; no peer tests this case ([TH] Gaps). HA now requires Python 3.13+, so the 3.11 `wait_for` case can't arise there.
- **Tracking registries stay out of the way.** HA's done callbacks are bare `set.remove` (HA `core.py:901, 933`; `config_entries.py:1575, 1603`), and so is AppDaemon's `safe_remove` (AD `futures.py:27-35`). Neither calls `.exception()`, so asyncio's never-retrieved report still fires. Sentry catches inside the wrapped coroutine and *re-raises*, so the task still holds the exception and asyncio's report also runs (SE `asyncio.py:158-163`).
- **Owner-spawned tasks: every exception counts.** `asyncio.TaskGroup._on_task_done` calls `task.exception()` and appends to `_errors` whether or not anyone else awaited the task (PY 3.11 `taskgroups.py:184-230`). anyio's `task_done` does the same (AN `_asyncio.py:705-745`). NetDaemon's tracker awaits each tracked task and logs every exception (ND `BackgroundTaskTracker.cs:18-38`). Textual's worker sends every non-cancel exception to the channel when `exit_on_error` is set (the default) (TX `worker.py:358-387`). Calling `.exception()` is legitimate there, because the owner *is* the awaiter and re-raises or reports.
- **The counter-example is Sentry.** It counts every escaping exception from every task (SE `asyncio.py:145-163`) and gets user complaints about caught exceptions reported as uncaught (getsentry/support#64; similar #422). It has already special-cased `StopAsyncIteration` as a false positive (sentry-python PR #4741).

For hassette this means `_done` merges two populations that peers keep apart: `spawn()`-ed tasks, where the owner criterion fits, and inherited implicit tasks, where unretrieved-only fits.

### Q5. Work created during teardown (#1947's shape)

**Answer: user-app frameworks accept it, track it, and wait for it up to a time limit. Only structured-concurrency libraries refuse it.**

| Peer | Policy | Evidence |
|---|---|---|
| HA | Accept and track. While `stopping` / `final_write`, `async_create_task` keeps adding to a fresh `_tasks` set, which `async_block_till_done` awaits in each later stage under a per-stage timeout. Tasks from before stage 2 get warned about and cancelled at the close stage. The entry and `hass` APIs never check state before creating a task | HA `core.py:1232-1262` ("Only tasks created after this point will be waited for"), `:1278-1306`; `core.py:874-934` (no state check) |
| AppDaemon | Accept. "Subsystems are able to create tasks during their stop methods". `AppManagement.stop()` is bounded to 3 s, then `asyncio.all_tasks()` is snapshotted and waited for 3 s | AD `appdaemon.py:395-436` |
| NetDaemon | Accept. The tracker's `DisposeAsync` loops "incase new tasks are added while we are waiting", 5 s total. `TrackBackgroundTask` doesn't check `_isDisposed` | ND `BackgroundTaskTracker.cs:12-60` |
| trio | Refuse: `RuntimeError("Nursery is closed to new arrivals")`; the system nursery closes at the end of the run | TR `src/trio/_core/_run.py:1434, 1950-1951, 2107-2114` |
| anyio | Refuse: "This task group is not active; no new tasks can be started." | AN `_asyncio.py:812, 831` |
| asyncio.TaskGroup | Refuse: "is finished" / "is shutting down". On 3.11, `create_task` is still allowed while exiting if tasks remain | PY 3.11 `taskgroups.py:154-159`; 3.14 `:189-195` |

The split follows who chose the scope. A nursery refuses, because the caller explicitly entered it and owns its end. App frameworks accept, because the user's shutdown code (network I/O in a hook) never chose the scope. Hassette's global-bucket rejection *raises into the caller's `create_task`* (`task_bucket.py:155-163`), which applies nursery semantics to a fallback the user never entered. No app-framework peer does that.

### Q6. Production failure records

**Answer: logging-based peers keep strings; only owner-await peers keep the exception object, and only the latter's record is the one tests read.**

- **HA `system_log`.** A `logging.Handler` on root at WARNING and above (HA `components/system_log/__init__.py:256-303`). It keeps a `DedupStore` (default 50) keyed by `(logger name, source (file, line), root_cause)`, with `count`, `first_occurred`, `timestamp`, the last 5 messages and `exception` as formatted text (`:136-251`). The exception object is not kept. It is exposed over websocket `system_log/list` and an optional `system_log_event`. Tests don't read it: the `hass` fixture reads the loop handler ([TH] source 1), and `fail_on_log_exception` patches `util.logging.log_exception` to re-raise (HA `plugins.py:1115-1130`). Entry setup and unload failures also land as strings on `ConfigEntry.reason` plus state (HA `config_entries.py:1185-1200`).
- **AppDaemon.** An app-state entity with string states (`initialize_error`, `compile_error`, `terminated`; AD `app_management.py:478, 628, 409`), plus logs. There is no `terminate_error` state.
- **NetDaemon.** `ApplicationState.Error` for load failures (ND `Application.cs:128-133`), plus logs.
- **Textual.** `App._exception` keeps the first exception object, and the same object is what `run_test` raises (TX `app.py:3263-3283, 2205-2218`).
- **trio/anyio/TaskGroup.** The record is the `ExceptionGroup` that propagates to the owner.

### Q7. Single channel vs per-site logging

**Answer: two shapes, and the peers split between them.**

- **The channel logs for the site (Textual).** Call sites in `message_pump.py` don't log. They call `app._handle_exception(error)`, which renders (`panic` or `_fatal_error`) and sets the return code (TX `message_pump.py:607, 669, 691, 704`; `app.py:3263-3283`). Workers write a devtools line first, then call the channel (TX `worker.py:375-384`).
- **Logging is the channel, and the record subscribes (HA).** Sites log on their own loggers: `self.logger.exception` per entry (HA `config_entries.py:1183`), module `_LOGGER.exception` in helpers. HA's `log_exception` helper finds *the caller's module logger* by stack inspection, so the line is attributed to the integration (HA `util/logging.py:169-184`). `system_log` is a passive handler. There is no failure API; the "channel" is `logging` plus a handler, and the test hook patches the one helper.
- **NetDaemon** logs at sites, and takes an optional user `ILogger` so lines carry the owner's category (ND `ObservableExtensions.cs:27-32`). **AppDaemon** logs at sites through `Error.<app>` loggers (AD `threads.py:925`, `app_management.py:380-384`).

Neither shape keeps per-site logging *alongside* a separate failure API. That is the shape #4636 built, and no peer has it [no source found]. Hassette's per-resource loggers already carry owner identity (map brief, `base.py:166-248`), which matches HA's model: a sink could be a handler on those loggers rather than a new call at each site. That option isn't in the map's A/B/C and deserves a line in the sketch.

### Q8. Hook failure vs stop success (#23)

**Answer: the peers diverge. HA, the closest peer, does not treat a raising unload as success.**

| Peer | Teardown hook raises → | Evidence |
|---|---|---|
| HA | `async_unload_entry` raising → `FAILED_UNLOAD` with `reason = str(exc)`, `async_unload` returns `False`. `FAILED_UNLOAD` is `recoverable=False`, so later unloads and reloads return `False` or are refused until HA restarts ([LO] Pattern 5). Returning `False` (custom integrations only) becomes `ConfigEntryError` and takes the same path; HA is retiring boolean returns (architecture discussion #1463). Also from the code: when unload raises, `_async_process_on_unload` is skipped, so on_unload callbacks don't run and entry tasks aren't cancelled. Inferred from the same code: a *coroutine* on_unload that raises becomes an unretrieved entry task (logged by the loop handler) and leaves the state `NOT_LOADED`, while a *sync* one that raises gives `FAILED_UNLOAD` | HA `config_entries.py:1111-1203`, `:354-381`, `:170`, `:1384-1390` |
| Textual | `on_unmount` raising goes through the pump loop to `_handle_exception`: return code 1, and `run_test` re-raises (Inferred path through `message_pump.py:660-670`) | TX `app.py:3263-3283` |
| trio/anyio/TaskGroup | Propagates to the owner | — |
| AppDaemon | `terminate()` raising → WARNING on `Error.<app>`, `terminate_app` returns `False`, but `stop_app` discards that and returns `True`. The `finally` still cancels futures, clears callbacks and sets state `terminated` | AD `app_management.py:365-417, 492-513` |
| NetDaemon | `DisposeAsync` raising → LogError "Unloading the app '{App}' failed", context set to `null`, so the state reads `Disabled` and `Disabled` is saved | ND `Application.cs:64-84, 93-98` |

Hassette sits with AppDaemon and NetDaemon today. Moving to HA's position fits CLAUDE.md's "HA-facing design follows HA conventions" and [LO]'s recommendation 3 (a non-recoverable app state). Unlike HA, hassette cancels the bucket even after a raising hook. That is better than HA, and keeping it doesn't conflict with reporting FAILED.

### Q9. Unowned tasks

**Answer: no peer has an explicit "unowned" bucket with a warn/track/refuse policy [no source found]. The closest shapes are listed below.**

- **trio has no unowned tasks at all.** The only escape is `spawn_system_task`: no inherited context, and a crash becomes `TrioInternalError` and cancels everything (TR `_run.py:2077-2142`).
- **anyio and TaskGroup on asyncio tolerate unowned tasks silently.** Raw tasks are "unmanaged" (AN `_asyncio.py:835-842`). They aren't cancelled by scopes or groups, and their failures go to the loop handler.
- **HA's root-owned buckets.** `hass._tasks` / `_background_tasks` are framework-root registries: waited for or cancelled at stop, with no per-integration attribution. They're the analogue of hassette's global bucket, but HA never seals them; they accept tasks to the end (Q5). The test-time policy is `verify_cleanup`: fail on lingering tasks unless `expected_lingering_tasks` is set ([TH] P4).
- **AppDaemon** treats `asyncio.all_tasks()` as the unowned set at shutdown and waits 3 s (AD `appdaemon.py:417-436`).

A defined unowned policy would go past what peers do. A "track, log, wait with a bound" policy, as in HA, AppDaemon and NetDaemon, is the peer-consistent default.

### Q10. Test-body tasks

**Answer: no peer marks the test task. They avoid the question through the criterion or the channel ([TH] Gaps, Q3). New details:** anyio's `run()` wrapper gives the test's root task a blank `TaskState(None, None)` (AN `_asyncio.py:2505-2513`). That makes it a *managed* root with no scope, but the test runner's loop handler (`:2345-2355`) doesn't consult it. HA's `verify_cleanup` diffs `asyncio.all_tasks()` against a snapshot taken before the test (HA `plugins.py:441-478`), with no origin marking. Nothing like `PROTECT_TASK` exists in any peer read.

## What this means for options A, B, C

| Question | Favours | Why |
|---|---|---|
| Q1 implicit attribution | Neither. Peers don't attribute | Hassette's inheritance is already past what peers do. HA's deprecation of ContextVar inference (PR #138161) argues against *widening* inference, but it targets parameters that can be passed explicitly. Implicit library tasks can't be, and HA's answer for those is "don't attribute" |
| Q2 framework-run callbacks | A | Owner known by construction at the dispatcher (AppDaemon, NetDaemon, Textual). Error handlers run with the callback (NetDaemon). That is A's entry-point fix |
| Q3 hooks | A | Peers tie hook-created work to an explicit owner object and cancel it at unload. Hassette's bucket is that object; A only fixes which bucket the hook runs under |
| Q4 criterion | A + split criterion | Every peer separates owner-spawned tasks from implicit ones. Neither A nor B as written does |
| Q5 teardown work | A + accept-and-bound | B's "refuse" option matches nurseries, not app frameworks |
| Q6/Q7 records and channel | Either | Textual's channel-logs-for-site and HA's logging-as-channel are both peer-backed. Per-site logs plus a separate API (#4636) is not |
| Q8 #23 | Independent decision | Peers diverge; HA, the closest peer, says not success |
| Q9 unowned | A | No peer has the explicit unowned policy B proposes |
| Q10 test body | A or C | Settled by the criterion, not by marking |

**Option B.** Its parts with peer backing (per-owner registry, cancel on unload with a bounded wait, owner-identity logging) already exist in `TaskBucket`. Its new parts (TaskBucket as a non-Resource scope, an unowned policy, scope-owned failure reporting) have no peer precedent and no peer evidence that they're needed. #3114 can stand alone as a refactor. Nothing in the peer evidence ties it to #4648.

**Option C.** Peers back both of its production fixes: they do the #1947 fix in spirit (no rejection at teardown), and the criterion fix matches HA and AppDaemon. It still doesn't route framework-run callbacks to the owner (Q2), and the map already shows C misses #4648's acceptance criteria 2 and 3.

**Recommended hybrid: A, plus:**

1. **Split failure criterion.** Tasks the bucket spawned itself (`spawn()`): the bucket is the owner and every exception counts, as in TaskGroup, anyio and NetDaemon's tracker. Implicit tasks that joined the bucket by inheritance: the done callback only discards them; failure is decided by a loop exception handler on never-retrieved exceptions (HA, AppDaemon). The handler identifies the task via `context["future"]` (PY `futures.py:97-101`; AppDaemon matches on it at `exceptions.py:49`) and looks up its bucket in a weak task→owner map, the shape of anyio's `_task_states`. That lookup is new [no source found for a peer doing it]. It needs the probe the map already lists, and must also check that the weak entry survives until the handler runs.
2. **Accept and bound work created during teardown.** Don't raise into `create_task` at teardown. Track the work and give it a bounded wait (HA, AppDaemon, NetDaemon). #1947 then doesn't depend on every entry point setting its context correctly.
3. **Error handlers run with the owner** (Q2). Peers don't say whether they should survive an app stop. NetDaemon's don't.

That keeps #4648 at build altitude. The decisions are independent enough for one sketch, apart from item 1, which needs a probe first.

## Consensus vs divergence for hassette's open decisions

**Consensus (peer-backed, adopt):**

- Implicit-task failures count only when unretrieved (HA, AppDaemon, anyio runner). Sentry is the only counter-example, and it draws complaints.
- A tracking registry must not retrieve the exception itself (HA, AppDaemon). Owners that await their own spawned tasks count every exception (TaskGroup, anyio, trio, NetDaemon).
- Work created during framework teardown is accepted and bounded (HA, AppDaemon, NetDaemon).
- Per-app owned work goes through an owner object with cancel-on-unload and a bounded wait (HA 10 s, NetDaemon 5 s, AppDaemon cancel).
- Framework-invoked user callbacks are attributed by the dispatcher that knows the owner, not by ambient context (AppDaemon `Error.<app>`, pyscript's `ast_ctx` logger, NetDaemon's user `ILogger`).
- Nobody marks test-body tasks.

**Divergence (needs a hassette decision; HA's position noted):**

- **Raising teardown hook** (#23): HA → `FAILED_UNLOAD`, non-recoverable. Textual → exit 1. AppDaemon and NetDaemon → stopped. HA-convention rule points to "not success".
- **Error-handler semantics.** NetDaemon's `onError` replaces logging (recovery). Hassette and Starlette's catch-all treat it as notification and still log ([HF]). Where it runs is not contested: inline with the callback.
- **Channel shape.** Textual's channel logs on the sites' behalf. HA's logging is the channel and the record is a handler. Both are viable; per-site logs plus a parallel API are not peer-backed.
- **Record content.** The exception object (Textual, structured concurrency) vs strings (HA, AppDaemon, NetDaemon). Hassette's harness needs the object, so it follows Textual.
- **Ambient creation-time attribution.** Textual (messages only), Sentry (reporting scope; false positives) and HA `current_entry` (resource cleanup only; being deprecated for explicit parameters) use it. None uses it for task lifetime.

## Open questions

- [ ] **Probe:** on 3.11 and 3.14, with `_done` no longer calling `.exception()`, does a loop handler receive `context["future"]` for an inherited task, and is a weak task→bucket entry still readable at that point? `Future.__del__` runs during deallocation; whether the weakref is cleared before the finalizer runs is Speculative here. Fallback: a `Task` subclass returned by the factory, carrying the owner.
- [ ] GC timing of the unretrieved criterion ([TH] Anti-Patterns) also affects production attribution: a reference cycle delays the report until `gc.collect`. Is a delayed, correctly attributed ERROR acceptable in production? (Tests can force `gc.collect()` before the read.)
- [ ] Should a hook keep using its owned tasks (AppDaemon order: cancel after `terminate()`), or should the owner signal cancellation before the hook (NetDaemon's token first)? Hassette matches AppDaemon today.
- [ ] HA skips cleanup after a raising unload. Hassette cancels the bucket regardless. Confirm the sketch keeps hassette's behaviour while adopting HA's FAILED reporting.
- [ ] Not verified: Textual's `on_unmount` exception path (Inferred through the pump loop); NetDaemon's skipped scope disposal when the app's `DisposeAsync` throws (Inferred); HA's coroutine-vs-sync on_unload difference (Inferred). None changes the recommendation.

## Sources

Code (all opened; permalink bases in the Source key):
- HA: `homeassistant/config_entries.py` (170, 354-381, 745-760, 1111-1203, 1376-1408, 1556-1604, 1607-1609), `homeassistant/core.py` (796-835, 854-934, 1191-1345, 1715-1746), `homeassistant/runner.py` (175-240), `homeassistant/components/system_log/__init__.py` (whole), `homeassistant/util/logging.py` (169-217), `homeassistant/helpers/{aiohttp_client.py:395-414, httpx_client.py:175-191, update_coordinator.py:135-157, entity_platform.py:450-461, event.py:225-241}`, `packages/pytest-homeassistant/pytest_homeassistant/plugins.py` (441-500, 735-815, 1115-1130)
- AppDaemon: `appdaemon/futures.py`, `appdaemon/adapi.py:3640-3728`, `appdaemon/utils/threading.py:78-108`, `appdaemon/threads.py:639-647, 841-1003`, `appdaemon/exceptions.py:46-56, 204-244`, `appdaemon/app_management.py:341-417, 492-513`, `appdaemon/appdaemon.py:390-436`
- pyscript: `custom_components/pyscript/function.py:28-38, 433-470`, `task_functions.py:25-55`, `eval.py:2717-2769`, `global_ctx.py:80-97`, `decorator.py:200-347`
- NetDaemon: `src/AppModel/NetDaemon.AppModel/Internal/Application.cs`, `.../Internal/Context/ApplicationContext.cs`, `src/HassModel/NetDaemon.HassModel/Internal/BackgroundTaskTracker.cs`, `.../DependencyInjectionSetup.cs:31-37`, `.../Internal/AppScopedHaContextProvider.cs:77,104`, `.../ObservableExtensions.cs`
- Textual: `src/textual/app.py` (2196-2218, 3263-3283, 3719-3750), `message_pump.py` (525-629, 650-705), `widget.py:4849-4851`, `worker.py:358-410`, `worker_manager.py:134-171`, `dom.py:320-330, 496-541`, `_context.py:17-18`, `message.py:52`
- trio: `src/trio/_core/_run.py` (1434, 1950-1951, 2077-2142)
- anyio: `src/anyio/_backends/_asyncio.py` (238-262, 555-600, 697-850, 2340-2360, 2495-2515, 2660-2685)
- sentry-python: `sentry_sdk/integrations/asyncio.py` (1-230)
- CPython (local stdlib 3.11.15 / 3.14.5): `asyncio/futures.py:94-105`, `asyncio/tasks.py:133-142`, `asyncio/taskgroups.py` (3.11: 150-230; 3.14: 189-195)

Issues, PRs, docs:
- https://github.com/home-assistant/core/pull/138161 — deprecate ContextVar config entry in coordinator (body and review thread read via `gh api`)
- https://github.com/home-assistant/core/pull/127980 — "We should avoid relying on ContextVar"; frenck's objection and emontnemery's resolution (comments read)
- https://github.com/home-assistant/core/pull/88265 — background tasks; elupus/balloob exchange leading to entry-tied tasks in #88335 (read via search highlight)
- https://contributors.home-assistant.io/core/internals/asyncio/ — "use the methods on the config entry, so the task is tied to the life of the entry" (fetched)
- https://contributors.home-assistant.io/blog/2024/03/13/deprecate_add_run_job/ — entry task methods as the integration path (search highlight)
- https://github.com/getsentry/support/discussions/64 — caught exceptions reported as uncaught by the asyncio integration (search highlight; no replies)
- https://github.com/getsentry/sentry-python/pull/4741 — `StopAsyncIteration` false positive (search highlight)
- https://github.com/getsentry/sentry-python/pull/1695 — asyncio integration captures task exceptions (search highlight)

Search tool: `exa-search` for all web lookups; `gh api` for HA PR/issue threads.
