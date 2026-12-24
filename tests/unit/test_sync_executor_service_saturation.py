"""Unit tests for SyncExecutorService saturation warnings and shutdown behavior.

Covers:
- Submission-time saturation WARNING fires near pool ceiling, rate-limited.
- Periodic probe emits saturation WARNING even when submissions have stopped.
- Python busy-loop worker interrupted within shutdown budget; name+stack logged.
- Shutdown does not raise; completes cleanly after interrupting Python worker.
- C-blocked worker (time.sleep) logged and abandoned; shutdown completes.
- Custom max_workers and shutdown_timeout change behavior; defaults apply when unset.

Uses the asyncio.Event/threading.Event gate pattern from regression-test-patterns.md to hold workers
across boundaries.

Construction, wiring, and dependency-graph tests live in
test_sync_executor_service_wiring.py.
"""

import asyncio
import contextlib
import os
import threading
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

import hassette.task_bucket.interruptible_executor as ie_module
from hassette.config import HassetteConfig, LifecycleConfig
from hassette.config.models import SYNC_EXECUTOR_JOIN_TIMEOUT_SECONDS
from hassette.core.sync_executor import (  # pyright: ignore[reportPrivateUsage]
    _DEFAULT_SATURATION_WARN_THRESHOLD,
    DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS,
    SATURATION_PROBE_INTERVAL_SECONDS,
    SyncExecutor,
)
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.exceptions import ConfigError
from hassette.resources.shutdown_deadline import deadline_in
from hassette.task_bucket.interruptible_executor import InterruptibleThreadPoolExecutor
from hassette.task_bucket.task_bucket import TaskBucket
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.unit.conftest import (
    TEST_TOKEN,
    await_worker_ready,
    live_pool,
    make_service,
    make_sync_executor_hassette,
    submit_busy_worker,
    submit_c_blocked_worker,
    timed_shutdown,
)


def shutdown_pool(svc: SyncExecutorService) -> None:
    """Tear down the service's pool without the join/interrupt loop — teardown, not under test."""
    live_pool(svc.sync_executor).shutdown(join_threads_or_timeout=False)


async def cancel_serve_task(task: "asyncio.Task[None]") -> None:
    """Cancel a serve() task the way the framework does and wait for it to settle."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, TimeoutError):
        await asyncio.gather(task, return_exceptions=True)


def _capture_saturation_warnings(sync_executor: SyncExecutor) -> list[tuple]:
    """Patch sync_executor.logger.warning to capture saturation warning calls.

    `log_saturation_rate_limited` is owned by the plain `SyncExecutor` capability class
    (moved in the SyncExecutor/SyncExecutorService split — see
    design/specs/015-sync-executor-split), so capability tests construct `SyncExecutor`
    directly rather than going through `make_service()`.
    """
    calls: list[tuple] = []
    sync_executor.logger.warning = lambda msg, *a: calls.append((msg, *a))  # pyright: ignore[reportAttributeAccessIssue]
    return calls


@contextlib.contextmanager
def saturation_probe(
    max_workers: int, outstanding: int = 0, **pool_kwargs: Any
) -> Iterator[tuple[SyncExecutor, list[tuple]]]:
    """Yield a SyncExecutor with `outstanding` submissions simulated, plus its captured warnings.

    Occupancy is set through the counter rather than real submissions — the probe only reads
    that counter, and blocking real workers would make the test slower and flakier. The pool is
    torn down on exit.
    """
    sync_executor = SyncExecutor()
    sync_executor.rebuild_pool(max_workers=max_workers, **pool_kwargs)
    sync_executor._outstanding_submissions = outstanding
    try:
        yield sync_executor, _capture_saturation_warnings(sync_executor)
    finally:
        live_pool(sync_executor).shutdown(join_threads_or_timeout=False)


class TestOnShutdown:
    @pytest.mark.anyio
    async def test_on_shutdown_calls_executor_shutdown_with_budget(self) -> None:
        """With no shutdown deadline set, on_shutdown passes the fixed join cap as the budget."""
        svc = make_service()

        shutdown_calls: list[dict] = []
        pool = live_pool(svc.sync_executor)
        original_shutdown = pool.shutdown

        def recording_shutdown(*args: object, **kwargs: object) -> None:
            shutdown_calls.append({"args": args, "kwargs": kwargs})
            original_shutdown(join_threads_or_timeout=False)

        pool.shutdown = recording_shutdown  # pyright: ignore[reportAttributeAccessIssue]

        await svc.on_shutdown()

        assert len(shutdown_calls) == 1
        assert shutdown_calls[0]["kwargs"].get("timeout") == SYNC_EXECUTOR_JOIN_TIMEOUT_SECONDS

    @pytest.mark.anyio
    async def test_on_shutdown_works_without_on_initialize(self) -> None:
        """on_shutdown tears down the pool even if on_initialize was never called.

        Unlike the old SyncExecutorService (which guarded on `hasattr(self, "executor")`
        because the pool didn't exist until on_initialize ran), the thinned service wraps
        a SyncExecutor whose pool is built at construction time — there is no window where
        the pool is absent, so on_shutdown has no no-op guard to test.
        """
        mock_hassette = make_sync_executor_hassette()
        svc = SyncExecutorService(mock_hassette)
        await svc.on_shutdown()

        with pytest.raises(RuntimeError, match="cannot schedule new futures after shutdown"):
            live_pool(svc.sync_executor).submit(lambda: None)


# Module-level constant relationship (probe interval >= suppress window)


class TestConstantInvariant:
    """Verify the coupling invariant documented in the module-level comments."""

    def test_probe_interval_gte_default_suppress_window(self) -> None:
        """Probe interval must be >= the default suppress window to prevent self-suppression
        at default settings.

        If the probe fires more often than the rate-limit expires, the probe
        would always find the rate-limit unexpired and silently suppress the WARNING.
        This is the coupling invariant documented in sync_executor_service.py.
        """
        assert SATURATION_PROBE_INTERVAL_SECONDS >= DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS, (
            f"Probe interval ({SATURATION_PROBE_INTERVAL_SECONDS}s) must be >= "
            f"default suppress window ({DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS}s) "
            "to prevent self-suppression"
        )

    def test_default_threshold_is_75_percent(self) -> None:
        """Default saturation warning threshold must be 75% to match command_executor pattern."""
        assert _DEFAULT_SATURATION_WARN_THRESHOLD == 0.75

    def test_module_defaults_match_lifecycle_config_field_defaults(self) -> None:
        """sync_executor.py's standalone-construction fallbacks must track LifecycleConfig's
        Field defaults exactly.

        These two values live in separate files with no structural link — rebuild_pool()'s
        keyword defaults exist only so SyncExecutor works without a HassetteConfig (e.g. in
        tests). If someone bumps the config default without updating the module constant,
        SyncExecutor instances built standalone would silently diverge from the documented
        default. This test turns that into a caught regression instead of a silent drift.
        """
        assert (
            LifecycleConfig.model_fields["sync_executor_saturation_warn_threshold"].default
            == _DEFAULT_SATURATION_WARN_THRESHOLD
        )
        assert (
            LifecycleConfig.model_fields["sync_executor_saturation_warn_rate_limit_seconds"].default
            == DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS
        )

    def test_config_defaults_match_command_executor(self) -> None:
        """Default threshold and rate-limit values agree with command_executor's defaults.

        The two subsystems are independently configurable (see #1041) — an operator can
        tune one without the other — but their defaults still agree so default behavior
        is unchanged from before the fields were surfaced as config.
        """
        config = HassetteConfig(token=TEST_TOKEN)
        assert (
            config.lifecycle.sync_executor_saturation_warn_threshold
            == config.lifecycle.command_executor_capacity_warn_threshold
        )
        assert (
            config.lifecycle.sync_executor_saturation_warn_rate_limit_seconds
            == config.lifecycle.command_executor_capacity_warn_rate_limit_seconds
        )


class TestSubmissionTimeSaturationWarning:
    """log_saturation_rate_limited() fires on submission when pool is near ceiling.

    These tests construct SyncExecutor directly (the capability class that now owns
    submit()/track_submission()/log_saturation_rate_limited(), moved from
    SyncExecutorService — see design/specs/015-sync-executor-split). They mock
    sync_executor.logger.warning directly rather than using caplog, because the
    project uses structlog which routes log output to JSON stdout rather than the
    standard Python logging handler that caplog intercepts.  Mocking the logger's
    warning method gives a clean, ordering-independent signal.
    """

    def test_warning_fires_at_threshold(self) -> None:
        """A WARNING is emitted when active workers reach/exceed the 75% threshold."""
        sync_executor = SyncExecutor()
        sync_executor.rebuild_pool(max_workers=2)
        gate = threading.Event()

        try:
            ready1 = threading.Event()
            ready2 = threading.Event()

            def block1() -> None:
                ready1.set()
                gate.wait(timeout=5)

            def block2() -> None:
                ready2.set()
                gate.wait(timeout=5)

            live_pool(sync_executor).submit(block1)
            live_pool(sync_executor).submit(block2)
            ready1.wait(timeout=HANG_GUARD_TIMEOUT_SECONDS)
            ready2.wait(timeout=HANG_GUARD_TIMEOUT_SECONDS)

            # Manually set active_workers to simulate what track_submission does.
            sync_executor._outstanding_submissions = 2

            warning_calls = _capture_saturation_warnings(sync_executor)

            sync_executor.log_saturation_rate_limited()

            assert any("approaching saturation" in str(c) for c in warning_calls), (
                f"Expected saturation WARNING; got calls: {warning_calls}"
            )

        finally:
            gate.set()
            live_pool(sync_executor).shutdown(join_threads_or_timeout=False)

    def test_warning_not_fired_below_threshold(self) -> None:
        """No WARNING is emitted when pool occupancy is below 75%."""
        # 0/4 → 0% occupancy, well below the 75% threshold
        with saturation_probe(max_workers=4) as (sync_executor, warning_calls):
            sync_executor.log_saturation_rate_limited()

        assert not any("approaching saturation" in str(c) for c in warning_calls), (
            "No WARNING expected when pool is below threshold"
        )

    def test_warning_not_fired_just_below_threshold(self) -> None:
        """No WARNING at 50% occupancy — the boundary case just under the 75% threshold."""
        # The threshold check is >=0.75, so 3/4 fires; 2/4 = 50% must not.
        with saturation_probe(max_workers=4, outstanding=2) as (sync_executor, warning_calls):
            sync_executor.log_saturation_rate_limited()

        assert not any("approaching saturation" in str(c) for c in warning_calls), (
            "No WARNING expected at 50% occupancy (below 75% threshold)"
        )

    def test_warning_fires_at_exact_threshold(self) -> None:
        """WARNING fires at exactly 75% occupancy (3/4 workers on max_workers=4 pool)."""
        with saturation_probe(max_workers=4, outstanding=3) as (sync_executor, warning_calls):
            sync_executor.log_saturation_rate_limited()

        assert any("approaching saturation" in str(c) for c in warning_calls), (
            "WARNING must fire at exactly 75% occupancy (at-threshold case)"
        )

    def test_warning_rate_limited_not_spammed(self) -> None:
        """Saturation WARNING is rate-limited: second call within window is suppressed."""
        with saturation_probe(max_workers=1, outstanding=1) as (sync_executor, warning_calls):
            # First call — should log
            sync_executor.log_saturation_rate_limited()
            first_count = len(warning_calls)
            assert first_count >= 1, "Expected at least one WARNING on first call"

            # Second call immediately — should be suppressed by rate-limit
            sync_executor.log_saturation_rate_limited()
            second_count = len(warning_calls)

        assert second_count == first_count, (
            f"Second call within rate-limit window should be suppressed; got {second_count - first_count} extra calls"
        )

    def test_warning_fires_again_after_window_expires(self) -> None:
        """After the rate-limit window expires, the WARNING fires again."""
        with saturation_probe(max_workers=1, outstanding=1) as (sync_executor, warning_calls):
            sync_executor.log_saturation_rate_limited()
            first_count = len(warning_calls)

            # Manually expire the rate-limit window
            sync_executor.saturation_warn_pacer.last_ts = (
                time.monotonic() - sync_executor.saturation_warn_rate_limit_seconds - 1.0
            )

            sync_executor.log_saturation_rate_limited()
            second_count = len(warning_calls)

        assert second_count > first_count, "WARNING should fire again after the rate-limit window expires"

    def test_warning_includes_worker_and_queue_counts(self) -> None:
        """The WARNING message includes active worker count and queue depth."""
        with saturation_probe(max_workers=1, outstanding=1) as (sync_executor, warning_calls):
            sync_executor.log_saturation_rate_limited()

        assert warning_calls, "Expected at least one saturation WARNING"
        msg = str(warning_calls[0])
        assert "outstanding submissions" in msg or "1/1" in msg, f"Expected saturation detail in WARNING; got: {msg}"

    def test_probe_fires_when_pool_saturated_and_no_submissions(self) -> None:
        """Periodic probe emits saturation WARNING even when no submissions arrive.

        This is the "8/8 workers stuck" scenario — all workers blocked, no new
        submissions, so the submission-time check never fires.  The probe in
        SyncExecutorService.serve() must still surface the saturation WARNING;
        we simulate one probe cycle by calling log_saturation_rate_limited()
        directly (which is exactly what serve()'s TimeoutError branch does),
        since waiting 30s for the real probe is impractical in a unit test.

        This test moved here (from TestPeriodicSaturationProbe) because it
        exercises SyncExecutor capability directly, not the serve() lifecycle
        loop — see TestPeriodicSaturationProbe below for the serve()-loop tests
        that remain on SyncExecutorService.
        """
        with saturation_probe(max_workers=2, outstanding=2) as (sync_executor, warning_calls):
            # Reset the pacer so the probe can fire immediately
            sync_executor.saturation_warn_pacer.last_ts = None

            sync_executor.log_saturation_rate_limited()

        assert any("approaching saturation" in str(c) for c in warning_calls), (
            "Probe must fire saturation WARNING when pool is fully saturated"
        )


class TestPeriodicSaturationProbe:
    """serve() loop emits the saturation WARNING via the periodic probe.

    The capability-level version of this scenario (calling log_saturation_rate_limited()
    directly against a plain SyncExecutor, without the serve() loop) now lives in
    TestSubmissionTimeSaturationWarning.test_probe_fires_when_pool_saturated_and_no_submissions
    — these remaining tests exercise the SyncExecutorService lifecycle (serve() task,
    shutdown_event, mark_ready) and stay on SyncExecutorService.
    """

    @pytest.mark.anyio
    async def test_serve_exits_on_shutdown_event(self) -> None:
        """serve() exits cleanly when the service-level shutdown_event is set.

        The framework calls request_shutdown() which sets self.shutdown_event (the
        per-service event), then cancels the serve task directly.  We simulate the
        cooperative-exit path by setting the service-level event and then cancelling,
        matching Service.shutdown() behavior.
        """
        svc = make_service(max_workers=2)
        with patch("hassette.core.sync_executor_service.SATURATION_PROBE_INTERVAL_SECONDS", 0.05):
            serve_task = asyncio.create_task(svc.serve())
            await asyncio.sleep(0)  # let serve run to mark_ready

            # Simulate framework shutdown: set the service-level shutdown_event then cancel.
            svc.shutdown_event.set()
            await cancel_serve_task(serve_task)
            assert serve_task.done()

        shutdown_pool(svc)

    @pytest.mark.anyio
    async def test_serve_calls_probe_on_each_cycle(self, caplog: pytest.LogCaptureFixture) -> None:
        """serve() calls sync_executor.log_saturation_rate_limited() on each probe cycle."""
        svc = make_service(max_workers=1)
        gate = threading.Event()
        ready = threading.Event()

        try:
            # Fill pool so saturation check would fire
            live_pool(svc.sync_executor).submit(lambda: (ready.set(), gate.wait(timeout=10)))
            ready.wait(timeout=HANG_GUARD_TIMEOUT_SECONDS)
            # Simulate full saturation via active counter
            svc.sync_executor._outstanding_submissions = 1
            # Reset the pacer so the probe can fire immediately
            svc.sync_executor.saturation_warn_pacer.last_ts = None

            probe_calls: list[None] = []
            original_log = svc.sync_executor.log_saturation_rate_limited

            def counting_probe() -> None:
                probe_calls.append(None)
                original_log()

            svc.sync_executor.log_saturation_rate_limited = counting_probe  # pyright: ignore[reportAttributeAccessIssue]

            with patch("hassette.core.sync_executor_service.SATURATION_PROBE_INTERVAL_SECONDS", 0.05):
                serve_task = asyncio.create_task(svc.serve())
                await asyncio.sleep(0)  # let serve run mark_ready
                # Wait long enough for at least 2 probe cycles
                await asyncio.sleep(0.2)
                # Cancel the task (how the framework shuts down serve())
                await cancel_serve_task(serve_task)

            assert len(probe_calls) >= 1, (
                f"serve() must call log_saturation_rate_limited() on each cycle; got {len(probe_calls)} calls"
            )

        finally:
            gate.set()
            shutdown_pool(svc)


class TestShutdownInterruptsPythonWorker:
    """Shutdown interrupts Python-busy-loop workers within budget; name and stack logged."""

    def test_python_worker_interrupted_within_budget(self) -> None:
        """A Python busy-loop worker is interrupted by async_raise(SystemExit) at shutdown.

        Uses the asyncio.Event gate pattern: gate holds the worker alive across the
        shutdown boundary, then shutdown runs with join_threads_or_timeout=True.
        """
        executor = InterruptibleThreadPoolExecutor(max_workers=1, thread_name_prefix="test-sync")
        terminated = threading.Event()
        submit_busy_worker(executor, terminated=terminated, reraise=True)

        budget = 3.0
        elapsed = timed_shutdown(executor, budget)

        assert terminated.is_set(), "Worker must have received SystemExit at shutdown"
        assert elapsed < budget * 1.5, f"Shutdown took {elapsed:.2f}s — expected < {budget * 1.5:.2f}s"

    def test_python_worker_name_and_stack_logged(self) -> None:
        """Straggler thread name and stack are logged before interruption.

        Patches log_thread_running_at_shutdown directly — avoids structlog/caplog
        ordering sensitivity (project uses structlog, which bypasses caplog).
        """
        executor = InterruptibleThreadPoolExecutor(max_workers=1, thread_name_prefix="hassette-sync")
        log_calls: list[tuple] = []
        submit_busy_worker(executor, reraise=True)

        def capture_log(name: str, ident: int) -> None:
            log_calls.append((name, ident))

        with patch.object(ie_module, "log_thread_running_at_shutdown", side_effect=capture_log):
            executor.shutdown(join_threads_or_timeout=True, timeout=2.0)

        assert log_calls, "Expected log_thread_running_at_shutdown to be called for straggler"
        assert any("hassette-sync" in name for name, _ in log_calls), (
            f"Expected thread name with 'hassette-sync' prefix; got: {log_calls}"
        )

    def test_shutdown_does_not_raise(self) -> None:
        """Shutdown never propagates an exception from the interrupt loop."""
        executor = InterruptibleThreadPoolExecutor(max_workers=1)
        submit_busy_worker(executor, reraise=True)

        # Must not raise — all interruption exceptions are suppressed
        executor.shutdown(join_threads_or_timeout=True, timeout=1.0)

    @pytest.mark.anyio
    async def test_on_shutdown_with_busy_worker_completes(self, caplog: pytest.LogCaptureFixture) -> None:
        """SyncExecutorService.on_shutdown() completes with a Python busy-loop worker."""
        svc = make_service(max_workers=1)
        terminated = threading.Event()
        submit_busy_worker(live_pool(svc.sync_executor), terminated=terminated, reraise=True)

        # on_shutdown runs executor.shutdown in a thread so the event loop stays live
        await asyncio.wait_for(svc.on_shutdown(), timeout=5.0)

        assert terminated.is_set(), "Worker must have received SystemExit via on_shutdown"


class TestShutdownCBlockedWorker:
    """C-blocked workers (time.sleep) are abandoned at budget expiry; shutdown completes."""

    def test_c_blocked_worker_shutdown_completes_within_budget(self) -> None:
        """Shutdown returns within budget even when a worker is blocked in time.sleep."""
        executor = InterruptibleThreadPoolExecutor(max_workers=1)
        submit_c_blocked_worker(executor)

        budget = 1.0
        elapsed = timed_shutdown(executor, budget)

        # Allow 30% margin for scheduling jitter
        assert elapsed < budget * 1.3, (
            f"Shutdown took {elapsed:.2f}s — expected < {budget * 1.3:.2f}s (budget={budget}s)"
        )

    def test_c_blocked_worker_does_not_raise(self) -> None:
        """Shutdown with a C-blocked worker must not propagate any exception."""
        executor = InterruptibleThreadPoolExecutor(max_workers=1)
        submit_c_blocked_worker(executor)

        # Must not raise — C-blocked thread is abandoned, not errored
        executor.shutdown(join_threads_or_timeout=True, timeout=0.5)

    def test_c_blocked_worker_straggler_is_logged(self) -> None:
        """C-blocked worker that survives the budget is logged at shutdown."""
        executor = InterruptibleThreadPoolExecutor(max_workers=1, thread_name_prefix="hassette-sync")
        log_calls: list[tuple] = []
        submit_c_blocked_worker(executor)

        def capture_log(name: str, ident: int) -> None:
            log_calls.append((name, ident))

        with patch.object(ie_module, "log_thread_running_at_shutdown", side_effect=capture_log):
            executor.shutdown(join_threads_or_timeout=True, timeout=0.5)

        assert log_calls, "Expected log_thread_running_at_shutdown to be called for C-blocked straggler"
        assert any("hassette-sync" in name for name, _ in log_calls), (
            f"Expected thread name with 'hassette-sync' prefix; got: {log_calls}"
        )

    @pytest.mark.anyio
    async def test_on_shutdown_c_blocked_completes_within_budget(self) -> None:
        """SyncExecutorService.on_shutdown() completes within budget with a C-blocked worker."""
        svc = make_service(max_workers=1)
        submit_c_blocked_worker(live_pool(svc.sync_executor))

        wall_start = time.monotonic()
        # The fixed join cap is clamped to what is left of the shutdown deadline: 1.0s here.
        svc._shutdown_deadline = deadline_in(1.0)
        await asyncio.wait_for(svc.on_shutdown(), timeout=3.0)
        elapsed = time.monotonic() - wall_start

        # 1.0s budget + 30% jitter
        assert elapsed < 1.3, f"on_shutdown took {elapsed:.2f}s — expected < 1.3s with 1.0s budget"


class TestConfigBehavior:
    """Custom max_workers changes behavior; defaults apply when unset."""

    def test_custom_max_workers_is_respected(self) -> None:
        """Executor uses the configured max_workers ceiling."""
        svc = make_service(max_workers=3)
        assert live_pool(svc.sync_executor)._max_workers == 3
        shutdown_pool(svc)

    def test_default_max_workers_is_reasonable(self) -> None:
        """Default max_workers is min(32, cpu_count + 4) — a reasonable pool ceiling."""
        config = HassetteConfig(token=TEST_TOKEN)
        expected = min(32, (os.cpu_count() or 1) + 4)
        assert config.lifecycle.sync_executor_max_workers == expected

    def test_join_budget_is_clamped_to_the_shutdown_deadline(self) -> None:
        """on_shutdown passes what is left of the shutdown deadline when it is under the join cap."""
        svc = make_service(max_workers=2)

        shutdown_kwargs: list[dict[str, Any]] = []
        pool = live_pool(svc.sync_executor)
        original = pool.shutdown

        def recording_shutdown(**kwargs: Any) -> None:
            shutdown_kwargs.append(kwargs)
            original(join_threads_or_timeout=False)

        pool.shutdown = recording_shutdown  # pyright: ignore[reportAttributeAccessIssue]

        async def run() -> None:
            svc._shutdown_deadline = deadline_in(3.7)
            await svc.on_shutdown()

        asyncio.run(run())

        assert shutdown_kwargs, "executor.shutdown must have been called"
        timeout = shutdown_kwargs[0].get("timeout")
        assert timeout is not None
        assert 3.0 < timeout <= 3.7, f"Expected the remaining deadline (~3.7s); got {timeout}"

    def test_default_saturation_warn_threshold_and_rate_limit(self) -> None:
        """Defaults preserve current behavior: 0.75 threshold, 30.0s rate-limit."""
        config = HassetteConfig(token=TEST_TOKEN)
        assert config.lifecycle.sync_executor_saturation_warn_threshold == 0.75
        assert config.lifecycle.sync_executor_saturation_warn_rate_limit_seconds == 30.0

    def test_custom_saturation_warn_threshold_and_rate_limit_are_respected(self) -> None:
        """on_initialize() threads the configured threshold/rate-limit into SyncExecutor."""
        svc = make_service(max_workers=2, saturation_warn_threshold=0.5, saturation_warn_rate_limit_seconds=10.0)
        assert svc.sync_executor.saturation_warn_threshold == 0.5
        assert svc.sync_executor.saturation_warn_rate_limit_seconds == 10.0
        shutdown_pool(svc)

    def test_lowered_threshold_fires_warning_earlier(self) -> None:
        """A lower configured threshold fires a WARNING at an occupancy that the default would not."""
        # 2/4 = 50% occupancy — below the 0.75 default, at the configured 0.5 threshold
        with saturation_probe(max_workers=4, outstanding=2, saturation_warn_threshold=0.5) as (
            sync_executor,
            warning_calls,
        ):
            sync_executor.log_saturation_rate_limited()

        assert any("approaching saturation" in str(c) for c in warning_calls), (
            "WARNING must fire at 50% occupancy when threshold is configured to 0.5"
        )

    def test_validator_rejects_threshold_outside_unit_interval(self) -> None:
        """sync_executor_saturation_warn_threshold must be within [0, 1]."""
        with pytest.raises(ConfigError, match="sync_executor_saturation_warn_threshold"):
            HassetteConfig(token=TEST_TOKEN, lifecycle={"sync_executor_saturation_warn_threshold": 1.5})


class TestTrackSubmission:
    """track_submission accurately tracks outstanding submissions via done-callback."""

    @pytest.mark.anyio
    async def test_track_submission_increments_outstanding_submissions(self) -> None:
        """track_submission increments _outstanding_submissions and decrements via done-callback.

        Constructs SyncExecutor directly — track_submission is a capability method that
        moved from SyncExecutorService to SyncExecutor (see design/specs/015-sync-executor-split).
        """
        sync_executor = SyncExecutor()
        sync_executor.rebuild_pool(max_workers=2)

        try:
            assert sync_executor._outstanding_submissions == 0

            blocking_gate = threading.Event()
            ready = threading.Event()

            def blocking_work() -> None:
                ready.set()
                blocking_gate.wait(timeout=5)

            future = live_pool(sync_executor).submit(blocking_work)
            sync_executor.track_submission(future)
            # Wrap before the worker can finish: callbacks run in registration order, so the
            # decrement is queued on the loop ahead of the wrapper's completion.
            wrapped = asyncio.wrap_future(future)

            await_worker_ready(ready)
            assert sync_executor._outstanding_submissions == 1, (
                "Outstanding submissions must be 1 while work is running"
            )

            blocking_gate.set()
            await wrapped
            assert sync_executor._outstanding_submissions == 0, (
                "Outstanding submissions must return to 0 after work completes"
            )

        finally:
            live_pool(sync_executor).shutdown(join_threads_or_timeout=False)

    @pytest.mark.anyio
    async def test_timed_out_submissions_stay_counted_until_workers_finish(self) -> None:
        """A pool full of timed-out but still blocked workers keeps warning about saturation."""
        sync_executor = SyncExecutor()
        # A zero rate limit lets the final check warn even though the submissions already did.
        sync_executor.rebuild_pool(max_workers=2, saturation_warn_rate_limit_seconds=0.0)
        gate = threading.Event()
        workers_started = threading.Barrier(3)

        def blocking_work() -> None:
            workers_started.wait(timeout=5)
            gate.wait(timeout=5)

        try:
            futures = [sync_executor.submit(blocking_work) for _ in range(2)]
            workers_started.wait(timeout=5)
            for future in futures:
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(future, timeout=0.01)
            # Let any decrement the timeouts wrongly scheduled run before checking the count.
            await asyncio.sleep(0)

            assert sync_executor._outstanding_submissions == 2, "Blocked workers must stay counted after a timeout"

            warning_calls = _capture_saturation_warnings(sync_executor)
            sync_executor.log_saturation_rate_limited()
            assert any("approaching saturation" in str(c) for c in warning_calls), (
                f"Expected saturation WARNING; got calls: {warning_calls}"
            )

            gate.set()
            # Joining the workers guarantees both decrements are already scheduled on the loop.
            await asyncio.to_thread(live_pool(sync_executor).shutdown)
            await asyncio.sleep(0)
            assert sync_executor._outstanding_submissions == 0, "Finished workers must be released"
        finally:
            gate.set()
            live_pool(sync_executor).shutdown(join_threads_or_timeout=False)

    @pytest.mark.anyio
    async def test_worker_from_replaced_pool_does_not_lower_new_count(self) -> None:
        """A worker that outlives its pool must not lower the count of the pool that replaced it."""
        sync_executor = SyncExecutor()
        sync_executor.rebuild_pool(max_workers=1)
        old_pool = live_pool(sync_executor)
        gate = threading.Event()
        started = threading.Event()

        def blocking_work() -> None:
            started.set()
            gate.wait(timeout=5)

        try:
            future = sync_executor.submit(blocking_work)
            # shutdown() cancels queued jobs, so the worker must already be running this one.
            await_worker_ready(started)
            old_pool.shutdown(join_threads_or_timeout=False)
            sync_executor.rebuild_pool(max_workers=1)
            sync_executor._outstanding_submissions = 1  # Stands in for a job on the new pool.

            gate.set()
            # submit() registers the count callback before the asyncio wrapper's, so its decrement
            # is queued on the loop first and has run once the future resolves.
            await asyncio.wait_for(future, timeout=HANG_GUARD_TIMEOUT_SECONDS)

            assert sync_executor._outstanding_submissions == 1
        finally:
            gate.set()
            live_pool(sync_executor).shutdown(join_threads_or_timeout=False)

    @pytest.mark.anyio
    async def test_run_in_thread_calls_saturation_check(self) -> None:
        """After run_in_thread submits work, track_submission is called (which calls log check)."""
        svc = make_service(max_workers=1)
        mock_hassette = svc.hassette

        track_calls: list[None] = []
        original = svc.sync_executor.track_submission

        def counting_track(future: object) -> None:
            track_calls.append(None)
            original(future)  # pyright: ignore[reportArgumentType]

        svc.sync_executor.track_submission = counting_track  # pyright: ignore[reportAttributeAccessIssue]

        tb = TaskBucket(mock_hassette, sync_executor=svc.sync_executor)

        done = threading.Event()

        def work() -> None:
            done.set()
            threading.Event().wait(timeout=0.5)

        future = tb.run_in_thread(work)
        done.wait(timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert len(track_calls) >= 1, "run_in_thread must call track_submission after submitting"

        await asyncio.wrap_future(future)
        shutdown_pool(svc)
