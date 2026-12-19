# Operational Resilience critique: spec 179 (re-challenge)

Target: `design/specs/179-one-step-hassette-build/design.md`. I read the code but did not run anything.

## Files examined

- `design/specs/179-one-step-hassette-build/design.md`, and the last line of `review-log.jsonl` (the first challenge's findings)
- `src/hassette/server.py` (create_core, serve, run, exit_after_run, hard_exit, the SIGINT thread)
- `src/hassette/context.py` (the ContextVars and `use`)
- `src/hassette/core/core.py` (`__init__`, `wire_services`, `run_forever`, `_start_wave`, `_fail_startup`, `_run_stop_stage`, `_run_foundation_stage`, `_run_stage`, `_shutdown_body`)
- `src/hassette/core/startup_tasks.py`
- `src/hassette/core/command_executor.py` (`serve`, shutdown flush), `execution_pipeline.flush_queue`
- `src/hassette/core/bus_service.py`, `scheduler_service.py`, `session_manager.py`, `logging_service.py`, `web_api_service.py`, `integration_service.py`, `runtime_query_service.py`, `websocket_service.py`
- `src/hassette/logging_.py` (`enable_basic_logging`)
- `src/hassette/task_bucket/task_bucket.py` (`TaskBucket.add`, `make_task_factory`, `make_exception_handler`, `owning_bucket`)
- `src/hassette/resources/base.py` (`_force_terminal`, `shutdown`), `resources/operations.py` (`start_children_and_wait`)
- `src/hassette/testing/_harness.py` (`__aenter__`, `start`, `_setup_loop_emulation`, `stop`, `_shut_down_children_and_streams`, `_restore_context_and_loop`)
- `tests/support/task_buckets.py`, `tests/support/fixtures.py` (`_start_module_harness`)
- `.claude/rules/core-startup.md`

## Fix check

- **ContextVars to plain slots (D5):** this fixes the cross-Context `ValueError`. It also drops a behavior the ContextVar gave for free, covered in Finding 3.
- **Call-time hooks (D4 C):** this removes the restore, but the module-scoped fixture depends on that restore. See Finding 2.
- **`depends_on` edge (D2):** the edge is correct. The stop-side cost is in Finding 1.
- **`create_core` enter failure:** I found no new defect here. Slots are restored on exit. Logging is left configured, which is the same as today. A failing `require_token` or startup task still bypasses `exit_after_run`, because `create_core` is called before the `try` in `run()` (`server.py:~228`) today too. Nothing is running yet at that point, so no task or thread is stranded.

## Findings

### Finding 1: The executor now stops after the bus in the stop stage, so a stuck bus costs telemetry the executor would have flushed

- Severity: MEDIUM. Type: Fragility. Design-level: Yes. Likelihood: rare.
- **Why it matters:** The executor's `serve()` flushes its write queue only when its own `shutdown_event` is set (`command_executor.py:~202-241`). The stop stage runs waves sequentially under one shared deadline (`core.py` `_run_stop_stage`, `run_waves`). Before this change the executor stopped concurrently with the bus. Now it only starts stopping after the bus and scheduler waves finish.
- **When it bites:** A handler or dispatch hang makes `BusService` shut down slowly (it waits on a dispatch-idle timeout). That consumes the stage deadline. At expiry `_run_stage` calls `child._force_terminal()` on every unfinished child (`core.py:~655`, `base.py:386`). `_force_terminal` cancels tasks and does not run `on_shutdown` or the flush. Even without a stage walk-away, `shutdown_batch(wave, deadline=self._shutdown_deadline)` gives the executor an already-expired deadline. I did not read `shutdown_batch`, so verify that part. The result is that the execution and invocation records queued during the slowest shutdowns are lost. Those are the records that explain the hang. The loss is silent in the DB, and the drop counters (`_dropped_overflow` and similar) are not guaranteed to count it. This needs a hung bus, so it is rare.
- **Evidence:** `core.py` `_run_stop_stage` and `_run_stage`, `_foundation_services` (session, database, sync executor only). `command_executor.py` `serve`. D2's stated benefit is "executor stops after the services that submit to it". The ledger does not weigh what the stage deadline does to the executor's last flush.
- **Design challenge:** The ordering guarantees the executor outlives submitters in the normal case. It trades that against a flush that now depends on every upstream wave finishing in time. Either the executor's flush moves to the foundation stage (it already finalizes the session and drains the DB there, under its own fixed budget), or D2 records the walk-away loss as accepted.
- **Classification:** User-directed. Options: (a) add `CommandExecutor` to the foundation stage ahead of the database; (b) accept it and say so in D2's Ratified cost.

### Finding 2: D4 C removes the restore that `_start_module_harness` relies on, so a stopped root keeps receiving the loop's tasks and failures

- Severity: MEDIUM. Type: Gap. Design-level: No. Likelihood: routine in module-scoped harness tests that call a real `hassette.shutdown()`.
- **Why it matters:** `tests/support/fixtures.py:33-63` documents the exact failure. After a test shuts the root down, the loop's factory still routes pytest-asyncio's next Task (including the teardown Task) into the stopped bucket. The fixture's workaround is to restore `harness._previous_task_factory` before `run_until_complete`. D4 C deletes that read. With the call-time factory, the instance slot still names the stopped root until `harness.stop()` exits the globals layer. Every new Task with no `CURRENT_BUCKET` then goes through `global_bucket.add(task, fallback=True)` (`task_bucket.py:143-161`, `make_task_factory`). That logs a "arrived after its owner stopped" WARNING per task and tracks the task in a dead bucket. The exception handler reports any unretrieved-exception failure of a pytest or other tool task to the stopped root's `report_failure` and sink. Nothing in D4's table covers "slot names a root whose shutdown stage already finished".
- **When it bites:** Routinely, in module harnesses whose tests exercise a real shutdown (the case the fixture comment exists for). It produces late-arrival WARNING noise, and it can fail tests that assert no late arrivals or an empty sink.
- **Evidence:** `fixtures.py:42-52`, `task_bucket.py:134-161` and `443-469`, `core.py` `_shutdown_body` (the restore being deleted).
- **Design challenge:** Production wants the late-arrival WARNING, since the `stopped_fallback_task_factory` arrangement exists to produce it for exit-time library tasks. A harness fixture wants none. Decide which target the call-time lookup returns for a root whose bucket is `shutdown_stage_finished`. If it returns "no target", exit-time library tasks stop warning. If it keeps returning the root, the fixture needs its own answer. This is a tension to settle explicitly.
- **Classification:** User-directed.

### Finding 3: Plain slots lose the context-copy semantics that kept threads and stragglers pointing at their own root

- Severity: MEDIUM. Type: Fragility. Design-level: Yes. Likelihood: rare.
- **Why it matters:** `ContextVar` values travel with `copy_context()` into sync-executor threads and tasks, and they survive `reset` in those copies. Plain slots do not. After `create_core` or the harness exits and restores the previous value:
  - A sync-executor thread that outlived the join (`core.py:~625` already logs "Sync executor threads still running") reads `get_hassette()` or `active_tz()` and gets `None` or `HassetteNotInitializedError`. Under `create_core` this window is covered because `exit_after_run` runs inside the `with`, but the harness has no such cover.
  - Under a nested harness (`AppTestHarness` inside a module harness), the restore points the slot at the outer root. Stragglers from the stopped inner root (a leftover callback or a late log formatter running `add_execution_id`/`active_tz`) now resolve to the outer root. Through D4's call-time lookup, tasks and failures from the inner root land in the outer root's bucket and sink, which can fail an unrelated outer test. `fallback=True` means those tasks are not cancelled.
- **When it bites:** A nested harness with a leaky app. The ledger accepts "two unrelated live roots unsupported", but this is a stopped root next to a live one, which D5's own table lists as supported ("Restores the outer root").
- **Evidence:** `context.py` (ContextVars and `use`), `task_bucket.py:479-492` (`owning_bucket` uses the task's admitting bucket first, so tasks admitted before the stop still report to the inner root; only unadmitted tasks fall back to the slot), `_harness.py:596-620`.
- **Design challenge:** The mitigation is `owning_bucket`'s admission attribute. Say in D5 that call-time resolution is only for tasks no bucket has admitted, and that the failure sink of a stopped root drops reports instead of raising. Otherwise the nested-harness row of D5's table overstates what is isolated.
- **Classification:** Auto-apply (document the boundary in D4/D5), plus a test for the nested case.

### Finding 4: The task factory is not chained and is never restored, so an embedder's own factory is lost permanently

- Severity: MEDIUM. Type: Approach-now. Design-level: No. Likelihood: rare.
- **Why it matters:** `make_task_factory` builds a plain `asyncio.Task` and ignores whatever factory was there (`task_bucket.py:455`). The exception handler is chained to `previous`; the factory is not. Today `_shutdown_body` restores the embedder's factory (`core.py:~725`). D4 C deletes that and says the loop "keeps pass-through hooks". For the exception handler that is true. For the factory it is not: eager task factories, OpenTelemetry/Sentry context-propagating factories and similar are dropped for the rest of the loop's life.
- **When it bites:** An embedder with a custom factory runs hassette on a loop that outlives the root. Standalone `hassette run` is unaffected.
- **Evidence:** `task_bucket.py:429-471`, `core.py:~725-730`, D4 C's table row "An embedder's loop after the root stops: Keeps pass-through hooks".
- **Design challenge:** Chain the factory to the previous one when it is installed (call it, then add the result to the bucket), or state that hassette owns the loop's factory. The table row should not say "pass-through" for something that is not.
- **Audience assumption:** embedders running hassette on a shared long-lived loop.
- **Classification:** Auto-apply (chain the previous factory).

### Finding 5: Never-started services get shut down in the harness, a new path the ledger assumes is safe without evidence

- Severity: MEDIUM. Type: Gap. Design-level: Yes. Likelihood: plausible.
- **Why it matters:** Today the harness builds only requested components. With one-step construction, roughly a dozen real services (`WebApiService`, `IntegrationService`, `RuntimeQueryService`, `TelemetryQueryService`, `LoggingService`, `SessionManager`, the file and UI watchers, `AppHandler` and its coordinator) are built, never started, and then `stop()` calls `resource.shutdown()` on every child, collecting errors into an `ExceptionGroup` that fails the test (`_harness.py` `_shut_down_children_and_streams`). The Assumed section covers construction I/O and `RuntimeQueryService` publishing, but nothing about shutdown. What I read is mostly guarded (`WebApiService.before_shutdown`/`on_shutdown` check `_server is not None`, `IntegrationService.close_store` checks `store`, `RuntimeQueryService.on_shutdown` iterates empty lists). One does not hold:
  - `LoggingService.on_shutdown` calls `_add_handler(loggers, self._stream_handler)` unconditionally (`logging_service.py:142-152`). If the harness passes a non-`None` stream handler, every harness stop re-adds it to the process-global `hassette` logger. `addHandler` dedupes only the same object, so the leak depends on whether the harness passes one handler or a new one per root. The ledger does not say what the harness passes as `stream_handler`.
  - `WebsocketService.before_shutdown` -> `send_connection_lost_event` is gated on `_bus_announced`, so it is safe, but it is a hook that touches `hassette.send_event` on a harness that may have no bus (spec 178 D2 drops those).
  - The harness tears down in `reversed(self.hassette.children)` order, which is constructor insertion order and not `depends_on` waves (`_harness.py`, `_shut_down_children_and_streams`). It starts in "production's dependency order" but stops in insertion order. The new executor-after-bus ordering (D2) is therefore never exercised by the harness. It only holds because `CommandExecutor` happens to be added before `BusService` in the constructor.
- **When it bites:** The first time a service's shutdown hook assumes a prior `on_initialize`. It shows up as an `ExceptionGroup` at harness teardown across many tests.
- **Evidence:** the files named above. I did not read every service's shutdown hooks (`FileWatcherService`, `WebUiWatcherService`, `TelemetryQueryService`, `AppHandler` and the coordinator were not checked).
- **Design challenge:** Add "a never-started service shuts down cleanly" to Assumed with a named check (a test that builds a full root and shuts it down with nothing started). State what `stream_handler` the harness passes (`None` avoids the leak). Pick whether harness teardown uses the waves, so D2's ordering is exercised.
- **Classification:** Auto-apply (add the assumption and the smoke test), User-directed for the teardown order.

### Finding 6: Whole-chain startup wave shift, with a serial executor wave in front of the bus

- Severity: TENSION. Type: Approach-now. Design-level: Yes. Likelihood: routine (a cost on every start).
- **Why it matters:** The edge puts `CommandExecutor` (level 1, depends on `DatabaseService`) before `BusService` (level 2). `SchedulerService`, `StateProxy`, `AppBootstrapCoordinator`, `AppHandler`, `RuntimeQueryService` and `WebApiService` each shift one level. Startup gets one more serial wave, with its own readiness wait and timeout (`_start_wave`, `core.py:447-492`). The dashboard's availability when HA is down also moves one wave later. The failure mode changes too: an executor start failure now fails its wave before the bus is attempted, so the user sees one named executor failure and not a joined report of both. That is fine, and arguably clearer. The ledger records the shift as a cost but not its size. The build task "suite timing measured" covers tests, not boot time.
- **When it bites:** Every boot, by the executor's initialization time (small unless the database is slow, since `DatabaseService` is already its own wave).
- **Design challenge:** None to change. Add a boot-time number to the Build checklist next to the suite timing.
- **Classification:** Auto-apply.

## Pushback

- **"The executor start edge creates a new startup failure mode."** I disagree. Any boot-time wave failure is already fatal (`_start_wave` -> `_fail_startup`). An executor that fails to start was already fatal in the shared wave. The edge only changes which wave reports it. The stop-side cost (Finding 1) is the real one.
- **"`create_core` enter must undo logging on failure."** I disagree. Exit is by process exit, one root per process is a CLAUDE.md rule, and `enable_basic_logging` is documented as single-writer. Restoring logging is machinery with no failure behind it (the project's own "name the failure before adding a guard" rule).
- **"`run_forever()`'s instance-slot check breaks the harness."** It does not. The harness never calls `run_forever()`. The check only fires for an embedder that skips `create_core`, which is the intent of D5 and matches Finding 4 of the first round.
- **"`LoopWatchdog`, `SyncExecutor` or sockets leak when the harness builds the tree and never starts it."** I checked and disagree. `SyncExecutor` allocates its pool in `SyncExecutorService.on_initialize` (`core-startup.md`), the watchdog is created only in `run_forever()` (`core.py:~345-366`, so the harness never has one), `LoggingService` creates its queue listener in `on_initialize`, and `DatabaseService.__init__` only builds a `WriteQueue`. `WebApiService.__init__` builds a child `Scheduler` and no socket.
- **"Reference captured before restart points at the old root."** Already ratified as a known limitation (first-round Finding 8). Not re-raised.
