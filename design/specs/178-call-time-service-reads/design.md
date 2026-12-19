# Design: Read services at call time, and open the event streams when the root runs

**Date:** 2026-12-18
**Status:** built
**Mode:** sketch
**Issues:** #4880
**Parent:** design/specs/177-resource-construction-model/design.md
**Prior art:** design/research/2026-12-18-resource-construction-peers/research.md, design/research/2026-12-18-root-build-boundary/research.md

## Summary

This picks up item 2 of the parent ledger, which implements the parent's D3: no service is read through the root while the service tree is built, and building the tree allocates nothing that must be closed. #4875 (item 1) has landed, so `Bus` and `Scheduler` no longer register anything at construction.

Today five classes read a service off the root in their constructors and store it: `Api` (`self._api_service`, `src/hassette/api/api.py`), `Bus` (`self.bus_service`, `src/hassette/bus/bus.py`), `Scheduler` (`self.scheduler_service`, `src/hassette/scheduler/scheduler.py`), and `CommandExecutor` and `ApiWriteRecorder` (`self.repository = TelemetryRepository(hassette.database_service)`, `src/hassette/core/command_executor.py`, `src/hassette/core/api_write_recorder.py`). `EventStreamService` (`src/hassette/core/event_stream_service.py`) creates its anyio memory streams in its constructor, and `Hassette.wire_services()` (`src/hassette/core/core.py`) passes `BusService` a clone of the receive end as a constructor argument. That is why `wire_services()` carries the "EventStreamService FIRST" and "must come after _bus_service/_scheduler_service" comments.

The change:
- `Api`, `Bus` and `Scheduler` read `self.hassette.<service>` where they use it, and their stored attributes go. That includes `ApiEntityDataMixin` (`src/hassette/api/entity_data.py`): its `_api_service` annotation goes, and its two `self._api_service.get_history_raw(...)` reads become `self.hassette.api_service` reads (the mixin already declares `hassette`).
- `CommandExecutor` and `ApiWriteRecorder` stop building their repository at construction (D3), and `CommandExecutor`'s class-level `repository` annotation goes with it.
- Stream timing, `BusService`'s receive clone and the harness's bus setup (`HassetteHarness._start_bus` in `src/hassette/testing/_harness.py`) change as D1 says; `send_event` before the streams open behaves as D2 says. `HarnessEventStreamService`'s docstring (`src/hassette/testing/_harness_resources.py`), which describes the bus's receive clone, is updated to match.
- The two build-order comments in `wire_services()` go. The order that explicit constructor arguments set (`executor=`, `database_service=`, `stream_handler=`) stays, as the parent's D3 says.

Out of scope: everything in the parent's items 3 and 4. `wire_services()` stays, service slots stay `X | None` with their not-wired guards, and the harness keeps building a partial root.

Homes for new state and behavior:
- Opening the streams: a method on `EventStreamService` (D1). The stream state lives on `EventStreamService`, derived from its streams (D2).
- `BusService`'s receive clone: a local inside `BusService.serve()` (D1).
- The database read: a `repository` property on `CommandExecutor` and `ApiWriteRecorder` (D3).

## Posture

- **Failure handling:** fail loudly, as in the parent.
- **Compatibility:** clean break (pre-v1). `send_event`'s behavior before the root runs gets a changelog note through the PR title or a migration note.
- **Scope:** the parent's D3 only: the five call-time reads, the stream timing, and the build-order comments. Nothing from the parent's items 3 and 4.
- **Rollout:** ship outright.
- **Hardening:** project defaults.
- **Altitude:** `build`. One session builds it; the code it cites is current.

## Decisions

### D1: When are the event streams created? (supersedes part of parent D3)

**Situation:** The parent's D3 says `EventStreamService` creates its streams "when it starts", meaning its `on_initialize`. That can't work. Every resource sends a STARTING status event through `Hassette.send_event` before any of its own hooks run (`handle_starting` in `src/hassette/resources/lifecycle.py`, called from `_initialize_body`), so `EventStreamService`'s own STARTING event would go out before its streams exist. `DatabaseService` also starts in a wave of its own before every other wave (`Hassette.run_forever`), and its STARTING and RUNNING events go through `send_event` too. Today those events wait in the channel's buffer (`hassette_event_buffer_size`, default 1000) until `BusService.serve()` drains it. The parent also adds `EventStreamService` to `BusService`'s `depends_on`, only so the stream exists before the bus starts.

**Deciding factor:** nothing allocated at construction, with one explicit place that creates the streams before any status event can be sent.

**Options:**
- **A:** The root opens the streams as the first step of running. `Hassette.run_forever()` calls an open method on `EventStreamService` before anything else, and the harness opens them in its bus setup (`HassetteHarness._start_bus`), right after it adds its `EventStreamService` and before it starts children; a harness without the bus has no streams to open. The open method raises unless the streams are unopened, so a second open on one root (a retried `run_forever()`, a reused harness started again) fails loudly instead of replacing the pair the bus is draining. `EventStreamService.receive_stream` raises while the streams are unopened. If the channel is already closed when `serve()` starts (a startup that failed and closed it first), taking the clone raises `ClosedResourceError`, the same error `serve()` raises today when it reads an already-closed clone. `EventStreamService`'s `on_initialize` only marks ready. `BusService` has no `stream` attribute: `serve()` takes the clone as a local as its first step (`async with <receive end>.clone() as stream:`), before it sets `_draining`, with no yielding await between them, and `close_event_streams` closes only the channel's own streams. The clone then exists only while the drain loop runs, so a startup that fails before the bus starts (`Hassette._fail_startup` → `close_streams_unless_draining`) has no clone to close. It needs no `depends_on` edge on `EventStreamService`, because the streams already exist before any wave starts, so the parent's edge isn't added.
- **B:** Create the streams lazily, on the first `send_event` or the first clone, whichever comes first.
- **C:** Keep creating them in the constructor, dropping this half of the parent's D3. Every test that builds a root must then close its streams, or the suite's fatal `ResourceWarning` filter fails it.

| | A | B | C |
|---|---|---|---|
| Building a root allocates streams | No | No | Yes |
| Status events before the first wave reach the buffer | Yes | Yes | Yes |
| Where the streams come from | One call at run start | Whichever caller is first | Constructor |
| A root that sent anything leaves streams to close | Only after it ran | Yes, even if never run | Always |
| New `depends_on` edge | None | None | None |
| What peers do | HA builds its `EventBus` in the root's constructor, but it holds nothing that must be closed. No peer brief covers channel timing. | unknown | HA (constructor) |

**Recommendation:** A, because the streams get created in one named place that runs before any status event, and a bare or failed build allocates nothing. B hides creation behind whoever calls first, and a test that sends one event to an unrun root still leaks. C is what the parent's re-challenge rejected: it would make the parent's item 3 (tests building full roots) close streams in every test.
**Pick B instead if** you'd rather not add an open call to the root's run path and the harness. **Pick C instead if** you'd rather leave stream timing alone and let item 3 deal with closing them.
**Reversibility:** easy (internal to the root, `EventStreamService` and the harness)
**Ratified:** Chose A (the root opens the streams as the first step of `run_forever()`, the harness opens them in its bus setup, a second open raises, and `BusService.serve()` holds the receive clone as a local, with no new `depends_on` edge) over B and C, so that building a root allocates nothing and the streams come from one named place ahead of every status event, accepting an explicit open call in two places and a third, unopened stream state (named in D2). HA has no channel at all (its bus dispatches directly), but adopting that is a bus redesign outside this issue.

### D2: What does `send_event` do before the streams are open? (supersedes part of parent D3)

**Situation:** The parent says "`send_event` on a root that never started now raises." Under D1, "never started" means the root never ran. Roots that are built but never run do get shut down, in tests and on some failed-build paths: `TestRootShutdown` in `tests/unit/core/test_core_coverage.py` builds a wired root and calls `shutdown()`. Shutdown sends status events through `send_event`. The root's own STOPPED event goes out in `Hassette._on_children_stopped`, and each child sends one from `Resource._shutdown_body` via `handle_stop`. Today an unwired root's `send_event` raises a not-wired error, and a root whose streams are closed drops each send with a DEBUG log (spec 134 D9). Nothing in production sends before `run_forever`.

**Deciding factor:** shutting down a root that never ran works without new guards, and a send nothing can deliver behaves the same before the streams open as after they close.

**Options:**
- **A:** Drop the send with a DEBUG log, as for closed streams: "no open channel" covers both. The three states come from the streams themselves, with no separate field: the stream pair is `None` until opened (unopened), set and not closed (open), or set and closed (closed). Each reader of `EventStreamService.event_streams_closed` sees: `event_streams_closed` is true only when the streams exist and are closed, so it keeps meaning "was open, now closed"; `Hassette.send_event` drops when the streams are unopened or closed and sends when open; `close_streams` is a no-op when unopened; the root's shutdown fallback (`Hassette._shutdown_body`) and the harness teardown keep their current checks, which now read false on an unopened service; and the test-reset helper's "already shut down" check in `src/hassette/testing/_reset.py` doesn't fire on an unrun root. While the service slot is `None` (the root was never wired), nothing changes: `Hassette.send_event` still raises the not-wired error, and the root-level `event_streams_closed` accessor still returns true, until the parent's item 3 removes the `None` slots.
- **B:** Raise, as the parent says. Every shutdown path that sends a status event then needs an "are the streams open" guard: the root's `_on_children_stopped`, its shutdown fallback, and each child's `handle_stop`.

| | A | B |
|---|---|---|
| Shutdown of a never-run root | Works as today | Needs guards in three places |
| A test sending to an unstarted harness | Dropped; its assertion fails instead | Raises at the send |
| Matches today's closed-stream rule | Yes | No |
| What peers do | n/a (no peer has a channel to close) | n/a |

**Recommendation:** A, because it keeps one rule for "nothing can deliver this" and needs no guards. B's only gain is a clearer error for a test that forgot to start its harness, and that test fails anyway when the event never arrives. The migration note says sends before the root runs are dropped, replacing the parent's "raises".
**Pick B instead if** a silent drop before start would hide a real misuse you expect users to make, such as sending from code that runs before `hassette run` starts the root.
**Reversibility:** easy
**Ratified:** Chose A (drop with a DEBUG log, as for closed streams, with the three stream states derived from the stream pair being `None` or closed rather than from a separate field) over B, so a never-run root shuts down with no new guards and one rule covers every undeliverable send, accepting that a test which sends before starting its harness fails at its assertion rather than at the send, and that an embedder who sends before running the root loses that event with only a DEBUG log (today it would be buffered and delivered).

### D3: How do `CommandExecutor` and `ApiWriteRecorder` reach the database at call time?

**Situation:** Both build `TelemetryRepository(hassette.database_service)` in their constructors. The repository stores the service and reads `.db` inside each coroutine (`src/hassette/core/telemetry/repository.py`; its docstring already promises it is "safe to instantiate before the database is ready"). The only construction-time read is the `hassette.database_service` argument. Other callers pass a database service they already hold: `SessionManager` (given it as an explicit constructor argument), `ListenerMissRecorder` (reads it at call time and builds a repository per flush), and six test sites that build `TelemetryRepository(db_svc)` directly. Three test fixtures replace `executor.repository` or `recorder.repository` with a mock, and `execution_pipeline.py` reads `executor.repository`.

**Deciding factor:** the smallest change that removes the construction-time read without disturbing the repository's other callers.

**Options:**
- **A:** `TelemetryRepository` takes a zero-argument getter that returns the database service. The executor and recorder pass `lambda: self.hassette.database_service`, and the other callers pass `lambda: <their service>`.
- **B:** `repository` becomes a property on `CommandExecutor` and `ApiWriteRecorder` that builds `TelemetryRepository(self.hassette.database_service)` on each access. The repository's constructor doesn't change.
- **C:** `TelemetryRepository` takes the root and reads `hassette.database_service` itself.

| | A | B | C |
|---|---|---|---|
| `TelemetryRepository` signature changes | Yes | No | Yes |
| Other callers change | 2 production, 6 test sites | None | All of them, which hold a service rather than a root |
| Fixtures that assign `.repository` keep working | Yes | No | Yes |
| A new object built per call | No | Yes | No |
| What peers do | n/a (internal) | n/a | n/a |

**Recommendation:** B, because it leaves `TelemetryRepository` and its eight other callers alone, and the repository is a thin wrapper with no state, so building one per access costs nothing that matters. Each access reflects the root's current database service. Because each access builds a new object, a method patched on one access doesn't carry to the next, so a test double for the repository has to be the object every access returns, not a patch on one access's result or a swapped database slot. The sites that rely on a stable `repository` today: the three fixtures that assign a mock repository (`tests/unit/core/_fixtures_command_executor.py`, `tests/unit/test_api_write_recording.py`), the ten that patch a method on `executor.repository` (`tests/unit/core/test_command_executor_pipeline_persist.py`, `test_command_executor_pipeline_queue.py`, `test_command_executor_pipeline_serve.py`), and `tests/integration/telemetry/test_api_write_records.py`, which calls through `recorder.repository`. A changes a constructor shared by callers that have no construction-time problem. C would make those callers build a root.
**Pick A instead if** you want `executor.repository` to stay one stable object that tests can replace by assignment. **Pick C instead if** every repository should be tied to a root.
**Reversibility:** easy
**Ratified:** Chose B (a `repository` property that builds a fresh `TelemetryRepository` from the root's database service on each access) over A and C, to remove the construction-time read without touching the repository or its other callers, accepting a stateless wrapper built per access, so a test double for the repository must be returned by every access.

## Assumed

- Parent D1 holds: resources keep reading services off the root `Hassette`, so the five classes read `self.hassette.<service>` at call time rather than taking it as an argument. Evidence: parent D1 (carried).
- Parent D3's call-time rule for `Api`, `Bus`, `Scheduler`, `CommandExecutor` and `ApiWriteRecorder` holds. Its stream timing and its `send_event` behavior are superseded by D1 and D2 here. Evidence: parent D3.
- Parent D5 has landed: `Bus` and `Scheduler` register nothing at construction, so nothing they do while being built needs their service. Evidence: commit `e19614e24` (#4889), which closed #4875.
- Parent D7 holds: the TaskBucket factory is unchanged. Evidence: parent D7 (carried).
- Parent item 2 says tests that swap a stored service attribute (`bus.bus_service = Mock(...)`, `scheduler.scheduler_service = ...`, `api._api_service = ...`) patch the root's slot instead. Item 3 later removes private slot writes from shared fixtures, so these are interim. Evidence: parent Breakdown item 2. Sites: `tests/integration/bus/test_bus.py`, `tests/integration/test_source_capture_integration.py`, `tests/integration/websocket/test_dispatch.py`, `tests/unit/test_api_write_recording.py`, `tests/unit/bus/test_bus_timeout_threading.py`, `tests/unit/test_forgotten_await_completeness.py`, `tests/pyright_probes/forgotten_await_probe.py`, `tests/support/factories.py`.
- Test sites that build `BusService(..., stream=...)` with their own stream lose that argument and feed events through the root's `EventStreamService` instead: `tests/integration/test_dispatch_unification.py`, `tests/integration/bus/test_execution_modes_guards.py` (twice), `tests/unit/core/test_bus_service_public_accessors.py`, `tests/support/factories.py`. Sites that read `bus_service.stream` lose it too: `tests/unit/test_harness_partial_start_cleanup.py`, `tests/unit/test_sync_executor_service_wiring.py`, `tests/unit/core/test_core_coverage.py`, `tests/support/helpers.py`. Evidence: Finding 2 of the sketch challenge (`review-log.jsonl`).
- The only other constructor reads of root attributes (`hassette.sync_executor`, `hassette.ws_url`, `hassette.pipeline_counters`) read plain objects created in `Hassette.__init__` or values derived from config, not services, so they don't depend on build order. Evidence: `src/hassette/core/core.py` (`self.sync_executor = SyncExecutor()`, `self.pipeline_counters = PipelineCounters()`), `ws_url` in `src/hassette/core/hassette_accessors.py`.
- No service restarts in-process, and the streams are single-use: once `BusService.serve()` exits, it closes the channel for good. So opening happens once per root run. Evidence: `.claude/rules/resource-lifecycle.md` ("Nothing restarts a service in-process"), `BusService.serve`/`close_event_streams`.
- Nothing in production calls `send_event` before `Hassette.run_forever()`. Evidence: the `send_event` callers in `src/hassette` are lifecycle status events, services' own work, and the harness.

## Build

- [x] Implementation and tests committed
- [x] Docs — none needed: no `docs/pages` page covers these internals, and `send_event`'s new drop-before-run behavior is carried by the PR title and body. Internal docs updated: `.claude/rules/resource-lifecycle.md` (stream opening, the loop-local clone) and `.claude/rules/tests-unit-bus.md` (helpers patch `bus.hassette.bus_service`).
- [x] Ship-time challenge

**Calls made during the build:**
- Test sites found by type-checking and running the suite, not from the Assumed lists: pyright over `tests/` plus the full suite turned up sites the lists missed (`tests/unit/core/test_shutdown_event_guard.py`, `tests/unit/bus/test_wait_for.py`, `tests/unit/bus/test_if_exists.py`, `tests/integration/test_core.py`, `tests/integration/test_event_stream_service.py`, `tests/pyright_probes/forgotten_await_probe.py`, and others).
- How the repository test doubles migrate (D3): a per-call subclass whose `repository` property returns one fixed `MagicMock` (`executor_with_repository_double()` in `tests/unit/core/_fixtures_command_executor.py`, inline in `tests/unit/test_api_write_recording.py`), following `make_scheduler`'s `_TestScheduler` pattern. Patching the class property would leak, because both helpers build instances from plain functions rather than fixtures with a teardown. (Superseded by the monkeypatched-fixture bullet below.)
- Service-swap test sites write the root's slot: `bus.hassette._bus_service = ...` and `scheduler.hassette._scheduler_service = ...` on a real root, or `hassette_mock.bus_service`/`scheduler_service` on a mock root. These are the interim writes parent item 3 later removes.
- The Summary lists `stream_handler=` among the arguments that set build order. It doesn't, so nothing was done about it.
- The open-state check is `EventStreamService.event_streams_open` (opened and not closed). `Hassette.send_event` drops when it is false. `event_streams_closed` keeps meaning "was open, now closed", so the two are not complements while unopened, which their docstrings say. The second open raises `RuntimeError`, the same type the not-wired and not-open errors use. (The two booleans were later replaced by `ChannelState`; see below.)
- `open_streams()` sits in `run_forever()` immediately after the `if not self._init_waves` wire_services guard, so an unwired root still gets the "call wire_services()" error.
- The harness keeps its `close_streams_unless_draining()` call before teardown. The bus takes no receive clone before its drain loop, and `HarnessEventStreamService.close_streams()` is a no-op, so the call's stream close does nothing under the harness. It still runs `dispatch_tracker.drain_stopped()`, which forgets events counted before a drain loop that never ran. Without that, a failed harness start waits out the 2 s dispatch-idle timeout in `BusService.on_shutdown`. `test_harness_closes_event_channel_when_bus_never_started` pins that the bus is idle after teardown (ship-time challenge, Finding 1).
- `BusService.close_event_streams()` was removed. Once the bus no longer held a clone it was a one-line wrapper, so `serve()`'s `finally` and `close_streams_unless_draining()` call `EventStreamService.close_streams()` directly, and that method's docstring now carries the dead-bus close's reasoning (spec 134 D9). This was chosen at the ship-time challenge (Finding 7), over the earlier call to keep it.
- Integration tests on a root that "has run" use a local `opened_hassette` fixture in `tests/integration/test_core.py` rather than opening streams in the shared `hassette_instance` fixture, because tests that drive `run_forever()` on that fixture would hit the second-open error.
- The channel's three states are a `ChannelState` enum (`UNOPENED`/`OPEN`/`CLOSED`) read through `EventStreamService.channel_state`, which replaced the service's `event_streams_open`/`event_streams_closed` booleans (ship-time challenge, Finding 3). The enum is still computed from the stream pair, so D2's "derived from the streams, not a separate field" holds. The root-level `Hassette.event_streams_closed` accessor stays as it was, since parent item 3 owns its unwired-root case. A dropped send's DEBUG line names the state (ship-time challenge, Finding 4).
- Repository test doubles are monkeypatched on the class for the test's scope rather than built as per-instance subclasses (ship-time challenge, Finding 6). The command-executor test files opt in with `pytestmark = pytest.mark.usefixtures("patch_command_executor_repository")`; the fixture returns one `MagicMock` per executor, and `make_executor`/`init_executor` fail when it is not active. The recorder's `rec` fixture patches `ApiWriteRecorder.repository` itself.
- `tests/integration/websocket/test_reconnect.py` sets its raising `send_event` mock through `monkeypatch`. Plain assignment left it on the module-scoped harness root, where the harness's own shutdown status events then raised, and the unretrieved task failure surfaced in whichever later test on that worker ran a GC (seen once as a `test_single_reporter.py` failure in a full local run).
