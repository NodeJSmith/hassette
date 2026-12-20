# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: The doubles are shaped like the classes, not the instances

Status: open
Recorded: 2026-12-20 (feat/1331-lightweight-app-test-utility)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/make_app.py

Issue:
`isinstance(app.states, StateManager)` is False, because `StatesDouble` wraps the autospec instead of being one. The other doubles come from `create_autospec` of the class, so attributes `Resource` sets only in `__init__` (`logger`, `hassette`, `task_bucket`) raise `AttributeError` on them (`app.bus.logger`).

Why deferred:
Both cases need unusual app code and fail loudly where they're hit. Spoofing `__class__` on `StatesDouble` and adding per-child instance attributes would add machinery for them. `docs/pages/testing/make-app.md` (Limits) documents both and shows how to assign a value.

Recommended follow-up:
If users' tests hit either case during migration from hand-built doubles (hautomate's `bare_app`), give `StatesDouble` a `__class__` of `StateManager` and set `logger`/`hassette`/`task_bucket` on each child double in `autospec_child`.

Acceptance criteria:
- `isinstance(app.states, StateManager)` is True, and `app.bus.logger` returns a logger, each pinned in `tests/integration/test_make_app.py`.

## KI-002: A task that swallows cancellation outlives the block and the test passes

Status: open
Recorded: 2026-12-20 (feat/1331-lightweight-app-test-utility)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/make_app.py

Issue:
`make_app` pushes `TaskBucket.cancel_all` onto the exit stack and ignores the names it returns of tasks still pending after its bounded wait. A task that catches `CancelledError` (a bare `except:` or `except BaseException`) keeps running after the block, the exit waits out the cancellation timeout (about 5.4 s in the challenge's probe), and the test passes. `cancel_all` logs a WARNING naming the task. HA core's `verify_cleanup` fixture fails a test that leaves tasks running.

Why deferred:
The trigger needs code that swallows cancellation, which linters flag, and the WARNING already names it. Documenting it follows the project's rule for hooks that ignore cancellation. D2's wording and `make-app.md` say so.

Recommended follow-up:
If lingering tasks turn up in users' suites, raise `RuntimeError` naming the tasks when `cancel_all` returns any, in both `make_app` and `AppTestHarness`.

Acceptance criteria:
- A `make_app` block whose app spawned a cancellation-swallowing task raises at exit, naming it.

## KI-003: Config is validated after the test root has started

Status: open
Recorded: 2026-12-20 (feat/1331-lightweight-app-test-utility)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/app_harness.py

Issue:
`construct_app` validates config after `start_harness` has started the root, in both `make_app` and `AppTestHarness`. A test that passes invalid config pays one harness start and stop (45 to 70 ms) before `AppConfigurationError` is raised.

Why deferred:
The cost is confined to tests that pass invalid config on purpose. Validating before the root starts would change what a config validator sees: with no current root, `active_tz()` and `date_utils.now()` read the system timezone and wall clock instead of the test's.

Recommended follow-up:
If invalid-config tests become a noticeable share of suite time, validate before `start_harness` and decide what clock validators should see.

Acceptance criteria:
- An invalid-config `make_app` call raises without starting a harness, and validators still see a documented clock.
