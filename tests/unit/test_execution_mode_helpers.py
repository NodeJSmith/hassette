"""Unit tests for the shared dispatch-bridge helpers in execution_mode.

Covers: run_with_stall_watch, run_through_guard, drain_pending_done, stall_threshold,
describe_stall_threshold, resolve_effective_timeout, STALL_THRESHOLD_SECONDS.
"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import MagicMock

import pytest
from hassette_wire import ExecutionMode

import hassette.execution_mode as execution_mode_module
from hassette.execution_mode import (
    STALL_THRESHOLD_SECONDS,
    ExecutionModeGuard,
    describe_stall_threshold,
    drain_pending_done,
    resolve_effective_timeout,
    run_through_guard,
    run_with_stall_watch,
    stall_threshold,
)
from hassette.testing import wait_for
from hassette.types.enums import GuardOutcome
from tests.support.cancel_probe import UnwindProbe
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, prime_guard

SHORT_STALL_THRESHOLD_SECONDS = 0.05
"""Stall threshold short enough for the watchdog to fire (or be cancelled) within a test."""


def no_timeout() -> None:
    """Resolve an invocation with no timeout, whose stall threshold is ``STALL_THRESHOLD_SECONDS``."""


@pytest.mark.parametrize(
    ("effective_timeout", "expected"),
    [
        (None, STALL_THRESHOLD_SECONDS),
        (30.0, STALL_THRESHOLD_SECONDS),
        (75.0, STALL_THRESHOLD_SECONDS),
        (100.0, 80.0),
        (300.0, 240.0),
        (600.0, 480.0),
    ],
)
def test_stall_threshold_follows_timeout_with_a_floor(effective_timeout: float | None, expected: float) -> None:
    assert stall_threshold(effective_timeout) == expected


@pytest.mark.parametrize(
    ("effective_timeout", "expected"),
    [
        (None, "60s (the default stall threshold)"),
        (30.0, "60s (the default stall threshold)"),
        (300.0, "240s (80% of its 300s timeout)"),
    ],
)
def test_describe_stall_threshold_names_the_source(effective_timeout: float | None, expected: str) -> None:
    assert describe_stall_threshold(stall_threshold(effective_timeout), effective_timeout) == expected


@pytest.mark.parametrize(
    ("timeout", "timeout_disabled", "default", "expected"),
    [
        (None, True, 600.0, None),
        (300.0, False, 600.0, 300.0),
        (None, False, 600.0, 600.0),
        (None, False, None, None),
    ],
)
def test_resolve_effective_timeout(
    timeout: float | None, timeout_disabled: bool, default: float | None, expected: float | None
) -> None:
    assert resolve_effective_timeout(timeout, timeout_disabled, lambda: default) == expected


def make_spawn() -> tuple[Callable[..., asyncio.Task[None]], list[asyncio.Task[None]]]:
    """Return a spawn callable (wrapping create_task) and the list of tasks it created."""
    tasks: list[asyncio.Task[None]] = []

    def spawn(coro: Coroutine[Any, Any, None], *, name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(coro, name=name)
        tasks.append(task)
        return task

    return spawn, tasks


class TestStallThresholdSeconds:
    def test_is_float(self) -> None:
        assert isinstance(STALL_THRESHOLD_SECONDS, float)

    def test_positive_value(self) -> None:
        assert STALL_THRESHOLD_SECONDS > 0


class TestRunWithStallWatch:
    @pytest.fixture(autouse=True)
    def short_stall_threshold(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(execution_mode_module, "STALL_THRESHOLD_SECONDS", SHORT_STALL_THRESHOLD_SECONDS)

    async def test_invocation_runs_to_completion(self) -> None:
        """invoke() is awaited and completes normally."""
        completed = False

        async def invoke() -> None:
            nonlocal completed
            completed = True

        warn = MagicMock()
        await run_with_stall_watch(invoke, warn, resolve_timeout=no_timeout)
        assert completed

    async def test_warn_not_called_on_fast_invocation(self) -> None:
        """Warn is not called when invoke completes before the threshold."""
        warn = MagicMock()

        async def invoke() -> None:
            pass

        await run_with_stall_watch(invoke, warn, resolve_timeout=no_timeout)
        warn.assert_not_called()

    async def test_warn_fires_with_threshold_past_deadline(self) -> None:
        """warn(threshold) fires after the threshold elapses and receives the armed threshold."""
        started = asyncio.Event()
        gate = asyncio.Event()
        warn_calls: list[float] = []

        def warn(threshold: float, _effective_timeout: float | None) -> None:
            warn_calls.append(threshold)
            gate.set()  # unblock the invocation once warn fires

        async def invoke() -> None:
            started.set()
            await gate.wait()

        threshold = SHORT_STALL_THRESHOLD_SECONDS
        task = asyncio.create_task(run_with_stall_watch(invoke, warn, resolve_timeout=no_timeout))
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        # warn.set() unblocks the gate, so awaiting the task is the deterministic
        # signal that the watchdog fired.
        await asyncio.wait_for(task, timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert warn_calls == [threshold], f"expected warn called with {threshold}, got {warn_calls}"

    async def test_watchdog_cancelled_on_completion(self) -> None:
        """The watchdog handle is cancelled when invoke completes — no late warn fires."""
        warn_calls: list[float] = []

        def warn(threshold: float, _effective_timeout: float | None) -> None:
            warn_calls.append(threshold)

        async def invoke() -> None:
            pass

        await run_with_stall_watch(invoke, warn, resolve_timeout=no_timeout)
        # sleep past the threshold; the watchdog should be cancelled by now
        await asyncio.sleep(0.15)
        assert warn_calls == []

    async def test_watchdog_cancelled_on_cancellation(self) -> None:
        """The watchdog is cancelled in finally even when invoke raises CancelledError."""
        started = asyncio.Event()
        warn_calls: list[float] = []

        def warn(threshold: float, _effective_timeout: float | None) -> None:
            warn_calls.append(threshold)

        async def invoke() -> None:
            started.set()
            await asyncio.sleep(10)  # will be cancelled

        task = asyncio.create_task(run_with_stall_watch(invoke, warn, resolve_timeout=no_timeout))
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.15)
        assert warn_calls == []


class TestDrainPendingDone:
    async def test_resolves_all_unresolved_futures(self) -> None:
        """drain_pending_done sets result on every unresolved future in the set."""
        loop = asyncio.get_running_loop()
        futures = {loop.create_future(), loop.create_future(), loop.create_future()}
        # drain_pending_done empties the set, so snapshot the futures first —
        # asserting over the drained set passes vacuously (all() of an empty set is True).
        snapshot = list(futures)
        drain_pending_done(futures)
        assert all(f.done() for f in snapshot)

    async def test_empties_the_set(self) -> None:
        """drain_pending_done discards all futures from the set."""
        loop = asyncio.get_running_loop()
        futures = {loop.create_future(), loop.create_future()}
        drain_pending_done(futures)
        assert len(futures) == 0

    async def test_skips_already_resolved_futures(self) -> None:
        """drain_pending_done does not error when a future is already resolved."""
        loop = asyncio.get_running_loop()
        already_done: asyncio.Future[None] = loop.create_future()
        already_done.set_result(None)
        futures = {already_done, loop.create_future()}
        drain_pending_done(futures)  # must not raise
        assert len(futures) == 0

    async def test_empty_set_is_a_noop(self) -> None:
        """drain_pending_done on an empty set does nothing."""
        futures: set[asyncio.Future[None]] = set()
        drain_pending_done(futures)  # must not raise
        assert len(futures) == 0


class TestRunThroughGuard:
    async def test_suppressed_resolves_future_inline(self) -> None:
        """SUPPRESSED outcome: resolve_done is called inline; await returns without hang."""
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        spawn, _tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()

        primed = await prime_guard(guard, spawn, pending_done, hang_guard_timeout=HANG_GUARD_TIMEOUT_SECONDS)

        # Second call — guard will SUPPRESS it; must return without hanging.
        warn = MagicMock()

        async def second_invoke() -> None:
            pass

        second_task = asyncio.create_task(
            run_through_guard(
                guard, spawn, pending_done, second_invoke, warn, "t2", no_timeout, owner_running=lambda: True
            )
        )
        await asyncio.wait_for(second_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not second_task.exception(), "second task raised unexpectedly"
        assert not pending_done, "the suppressed trigger left its future behind"

        primed.gate.set()
        await asyncio.wait_for(primed.running_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    async def test_dropped_resolves_future_inline(self) -> None:
        """DROPPED outcome: future is resolved inline; function returns."""
        guard = ExecutionModeGuard(ExecutionMode.QUEUED, cap=1)
        spawn, _tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()

        async def invoke_queued() -> None:
            pass

        async def invoke_dropped() -> None:
            pass

        primed = await prime_guard(
            guard, spawn, pending_done, invoke_queued=invoke_queued, hang_guard_timeout=HANG_GUARD_TIMEOUT_SECONDS
        )

        # Third — queue is full; this should be DROPPED and return quickly.
        third = asyncio.create_task(
            run_through_guard(
                guard, spawn, pending_done, invoke_dropped, MagicMock(), "d", no_timeout, owner_running=lambda: True
            )
        )
        await asyncio.wait_for(third, timeout=HANG_GUARD_TIMEOUT_SECONDS)

        primed.gate.set()
        await asyncio.wait_for(primed.running_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert primed.queued_task is not None
        await asyncio.wait_for(primed.queued_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    async def test_ran_awaits_done_future(self) -> None:
        """RAN outcome: await completes after the spawned task finishes."""
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        spawn, _tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()

        completed = False

        async def invoke() -> None:
            nonlocal completed
            completed = True

        await run_through_guard(
            guard, spawn, pending_done, invoke, MagicMock(), "name", no_timeout, owner_running=lambda: True
        )

        assert completed
        # After successful await, pending_done should be empty (future resolved via done-callback).
        assert len(pending_done) == 0

    async def test_pending_done_holds_only_triggers_that_have_not_started(self) -> None:
        """A trigger's future is in pending_done while it is queued and leaves when its invocation starts."""
        guard = ExecutionModeGuard(ExecutionMode.QUEUED)
        spawn, _tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()
        queued_started = asyncio.Event()
        finish_queued = asyncio.Event()

        async def invoke_queued() -> None:
            queued_started.set()
            await finish_queued.wait()

        primed = await prime_guard(
            guard, spawn, pending_done, invoke_queued=invoke_queued, hang_guard_timeout=HANG_GUARD_TIMEOUT_SECONDS
        )
        assert primed.queued_task is not None
        assert len(pending_done) == 1, "only the queued trigger's future, not the running one's"

        primed.gate.set()
        await asyncio.wait_for(queued_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not pending_done
        assert not primed.queued_task.done(), "the dispatch still waits for its invocation"

        finish_queued.set()
        await asyncio.wait_for(primed.queued_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    async def test_spawn_called_with_keyword_name(self) -> None:
        """Spawn is called with name as a keyword argument."""
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        spawn_calls: list[dict] = []

        async def invoke() -> None:
            pass

        def spawn(coro: Coroutine[Any, Any, None], *, name: str) -> asyncio.Task[None]:
            spawn_calls.append({"name": name})
            return asyncio.create_task(coro, name=name)

        pending_done: set[asyncio.Future[None]] = set()
        await run_through_guard(
            guard, spawn, pending_done, invoke, MagicMock(), "my-task", no_timeout, owner_running=lambda: True
        )

        assert len(spawn_calls) == 1
        assert spawn_calls[0]["name"] == "my-task"

    async def test_dropped_at_drain_time_resolves_its_own_future(self) -> None:
        """A queued factory whose spawn raises at drain time resolves its own future (#1805).

        ``ExecutionModeGuard.drain_next`` drops such a factory and keeps draining rather than
        propagating the error, so nothing downstream would ever resolve the bridge future — the
        outer dispatch task would stay parked on ``await done`` forever.
        """
        guard = ExecutionModeGuard(ExecutionMode.QUEUED)
        pending_done: set[asyncio.Future[None]] = set()

        rejecting = False

        def spawn(coro: Coroutine[Any, Any, None], *, name: str) -> asyncio.Task[None]:
            if rejecting:
                coro.close()  # close the rejected coroutine so it is never "never awaited"
                raise RuntimeError("spawn rejected")
            return asyncio.create_task(coro, name=name)

        async def invoke_queued() -> None:
            raise AssertionError("the queued factory must never run once its spawn is rejected")

        primed = await prime_guard(
            guard, spawn, pending_done, invoke_queued=invoke_queued, hang_guard_timeout=HANG_GUARD_TIMEOUT_SECONDS
        )

        # Start rejecting, then let the running invocation finish so drain_next pops the queued factory
        # and its spawn is rejected.
        rejecting = True
        primed.gate.set()

        await asyncio.wait_for(primed.running_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert primed.queued_task is not None
        await asyncio.wait_for(primed.queued_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert len(pending_done) == 0
        assert len(guard.pending) == 0

    async def test_single_mode_spawn_failure_propagates_and_resolves_future(self) -> None:
        """On the non-drain paths the spawn error still reaches the caller, future resolved.

        Unlike the QUEUED drain path above, nothing swallows the error here, so the caller sees
        it — and the bridge future is still resolved rather than left pending.
        """
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        pending_done: set[asyncio.Future[None]] = set()

        def spawn(coro: Coroutine[Any, Any, None], *, name: str) -> asyncio.Task[None]:  # noqa: ARG001
            coro.close()
            raise RuntimeError("spawn rejected")

        async def invoke() -> None:
            raise AssertionError("never reached")

        with pytest.raises(RuntimeError, match="spawn rejected"):
            await run_through_guard(
                guard, spawn, pending_done, invoke, MagicMock(), "n", no_timeout, owner_running=lambda: True
            )

        assert len(pending_done) == 0

    async def test_queued_invocation_skipped_once_owner_stopped(self) -> None:
        """A queued invocation skipped once its owner stops returns OWNER_STOPPED, not parks."""
        guard = ExecutionModeGuard(ExecutionMode.QUEUED)
        spawn, tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()
        running = True

        async def invoke_queued() -> None:
            raise AssertionError("the queued invocation must not start after its owner stopped")

        primed = await prime_guard(
            guard,
            spawn,
            pending_done,
            invoke_queued=invoke_queued,
            owner_running=lambda: running,
            hang_guard_timeout=HANG_GUARD_TIMEOUT_SECONDS,
        )

        running = False
        primed.gate.set()

        await asyncio.wait_for(primed.running_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert primed.queued_task is not None
        assert (
            await asyncio.wait_for(primed.queued_task, timeout=HANG_GUARD_TIMEOUT_SECONDS) is GuardOutcome.OWNER_STOPPED
        )
        assert len(tasks) == 1
        assert len(pending_done) == 0
        assert len(guard.pending) == 0

    async def test_invocation_skipped_when_owner_stopped_before_start(self) -> None:
        """The guard returns ``GuardOutcome.OWNER_STOPPED`` unspawned when the owner stopped before it starts."""
        guard = ExecutionModeGuard(ExecutionMode.RESTART)
        spawn, tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()

        async def invoke() -> None:
            raise AssertionError("never reached")

        outcome = await run_through_guard(
            guard, spawn, pending_done, invoke, MagicMock(), "n", no_timeout, owner_running=lambda: False
        )

        assert outcome is GuardOutcome.OWNER_STOPPED
        assert tasks == []
        assert len(pending_done) == 0

    async def test_drain_pending_done_resolves_queued_accepted_futures(self) -> None:
        """drain_pending_done after guard.release() resolves futures from QUEUED_ACCEPTED runs."""
        guard = ExecutionModeGuard(ExecutionMode.QUEUED)
        spawn, _tasks = make_spawn()
        pending_done: set[asyncio.Future[None]] = set()

        async def invoke_queued() -> None:
            pass

        primed = await prime_guard(
            guard, spawn, pending_done, invoke_queued=invoke_queued, hang_guard_timeout=HANG_GUARD_TIMEOUT_SECONDS
        )

        # Release by hand (what ``guard.release`` does, minus its own drain), then drain.
        detached = guard.detach()
        assert detached is not None
        detached.cancel()
        drain_pending_done(pending_done)

        # The drain ends the queued trigger's dispatch; the cancelled run's own task ends the other.
        assert primed.queued_task is not None
        await asyncio.wait_for(primed.queued_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await asyncio.wait_for(primed.running_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert len(pending_done) == 0


class TestSelfRelease:
    """``release``/``release_keeping_caller`` called from the tracked invocation's own callback."""

    async def run_self_releasing(self, release_from_child_task: bool) -> list[str]:
        """Dispatch one ``single`` invocation that releases its own guard mid-callback.

        Returns the event log. With ``release_from_child_task`` the release runs in a separate
        task created from the callback's context, the way a sync callback's facade call does;
        otherwise it runs inside the tracked task itself.
        """
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        pending_done: set[asyncio.Future[None]] = set()
        spawn, _tasks = make_spawn()
        log: list[str] = []
        released = asyncio.Event()
        resume = asyncio.Event()

        async def do_release() -> None:
            guard.release_keeping_caller(pending_done)
            log.append("released")
            released.set()

        async def invoke() -> None:
            if release_from_child_task:
                await asyncio.create_task(do_release())
            else:
                await do_release()
            await resume.wait()
            log.append("callback finished")

        dispatch = asyncio.create_task(
            run_through_guard(
                guard, spawn, pending_done, invoke, MagicMock(), "self-release", no_timeout, owner_running=lambda: True
            )
        )
        await asyncio.wait_for(released.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await asyncio.sleep(0)
        assert not dispatch.done(), "the dispatch must keep waiting while the detached callback runs"
        assert guard.current_task is None
        resume.set()
        await asyncio.wait_for(dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        return log

    async def test_release_keeping_caller_inside_tracked_task_detaches_it(self) -> None:
        log = await self.run_self_releasing(release_from_child_task=False)
        assert log == ["released", "callback finished"]

    async def test_release_keeping_caller_from_invocation_context_detaches_it(self) -> None:
        """A release in another task carrying the invocation's context (sync facade shape) detaches too."""
        log = await self.run_self_releasing(release_from_child_task=True)
        assert log == ["released", "callback finished"]

    async def test_release_from_invocation_context_cancels(self) -> None:
        """``release()`` from a task carrying the invocation's context still cancels it.

        The bus shape: a handler that cancels its own subscription is stopped.
        """
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        pending_done: set[asyncio.Future[None]] = set()
        spawn, tasks = make_spawn()
        release_task: list[asyncio.Task[None]] = []

        async def release() -> None:
            guard.release(pending_done)

        async def invoke() -> None:
            release_task.append(asyncio.create_task(release()))
            await asyncio.Event().wait()

        dispatch = asyncio.create_task(
            run_through_guard(
                guard, spawn, pending_done, invoke, MagicMock(), "self-release", no_timeout, owner_running=lambda: True
            )
        )
        await asyncio.wait_for(dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await asyncio.wait_for(release_task[0], timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert tasks[0].cancelled()
        assert not pending_done

    async def test_release_from_unrelated_task_cancels(self) -> None:
        guard = ExecutionModeGuard(ExecutionMode.SINGLE)
        pending_done: set[asyncio.Future[None]] = set()
        spawn, tasks = make_spawn()
        primed = await prime_guard(guard, spawn, pending_done)

        guard.release(pending_done)
        await asyncio.gather(tasks[0], return_exceptions=True)
        await asyncio.sleep(0)

        assert tasks[0].cancelled()
        assert not pending_done
        primed.gate.set()

    async def test_self_release_ends_queued_dispatches_while_the_callback_runs(self) -> None:
        """Triggers queued behind a run that releases its own guard end at once; the run's own dispatch waits for it."""
        guard = ExecutionModeGuard(ExecutionMode.QUEUED)
        pending_done: set[asyncio.Future[None]] = set()
        spawn, _tasks = make_spawn()
        started = asyncio.Event()
        release_now = asyncio.Event()
        finish = asyncio.Event()

        async def releasing_run() -> None:
            started.set()
            await release_now.wait()
            guard.release_keeping_caller(pending_done)
            await finish.wait()

        async def never_runs() -> None:
            raise AssertionError("a trigger dropped by the release must not run")

        def dispatch(invoke: Callable[[], Coroutine[Any, Any, None]]) -> asyncio.Task[GuardOutcome]:
            return asyncio.create_task(
                run_through_guard(
                    guard, spawn, pending_done, invoke, MagicMock(), "n", no_timeout, owner_running=lambda: True
                )
            )

        own_dispatch = dispatch(releasing_run)
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        queued = [dispatch(never_runs), dispatch(never_runs)]
        await wait_for(lambda: len(guard.pending) == 2, timeout=HANG_GUARD_TIMEOUT_SECONDS)

        release_now.set()
        await asyncio.wait_for(asyncio.gather(*queued), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not own_dispatch.done(), "the releasing run's own dispatch must wait for it to finish"

        finish.set()
        await asyncio.wait_for(own_dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not pending_done

    @pytest.mark.parametrize("mode", [ExecutionMode.QUEUED, ExecutionMode.RESTART])
    async def test_release_ends_waiting_dispatches_while_the_cancelled_run_unwinds(self, mode: ExecutionMode) -> None:
        """A slow cleanup in the cancelled run doesn't hold back the trigger waiting behind it."""
        guard = ExecutionModeGuard(mode)
        pending_done: set[asyncio.Future[None]] = set()
        spawn, tasks = make_spawn()

        async def never_runs() -> None:
            raise AssertionError("a trigger dropped by the release must not run")

        probe = UnwindProbe()
        own_dispatch = asyncio.create_task(
            run_through_guard(
                guard,
                spawn,
                pending_done,
                probe.run_until_cancelled,
                MagicMock(),
                "n",
                no_timeout,
                owner_running=lambda: True,
            )
        )
        await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        waiting = asyncio.create_task(
            run_through_guard(
                guard, spawn, pending_done, never_runs, MagicMock(), "q", no_timeout, owner_running=lambda: True
            )
        )
        # The waiting trigger is queued, or (restart) has cancelled the first run and is waiting on its cleanup.
        await wait_for(
            lambda: len(guard.pending) == 1 or probe.cleanup_started.is_set(), timeout=HANG_GUARD_TIMEOUT_SECONDS
        )

        guard.release(pending_done)
        await asyncio.wait_for(waiting, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not own_dispatch.done(), "the cancelled run's own dispatch must wait for it to unwind"

        probe.cleanup_gate.set()
        await asyncio.wait_for(own_dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert tasks[0].cancelled()
