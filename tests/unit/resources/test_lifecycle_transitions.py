"""Tests for LifecycleMixin status transitions and the shutdown STOPPING path.

Verifies:
- _force_terminal() sets STOPPED directly
- handle_running() idempotency is preserved (already RUNNING → early return, no setter)
- Same-state setter assignment is a no-op
- handle_failed() leaves an already-terminal resource unchanged
- handle_crash() leaves an already-terminal resource unchanged
- handle_failed() idempotency (already FAILED → early return)
- handle_starting() idempotency (already STARTING → early return)
- handle_crash() idempotency (already CRASHED → early return)
- start() idempotency (task already running → early return)
- start()/cancel() raise off the loop thread
- cancel() cancels a running init task
- wait_ready(timeout=...) raises TimeoutError when not ready and returns once ready

Shutdown STOPPING path:
- shutdown() sets STOPPING before hooks run (Resource)
- shutdown() sets STOPPING before hooks run (Service)
- Full shutdown sequence: RUNNING → STOPPING → STOPPED
- RUNNING → STOPPED direct assignment applies (natural service completion via _serve_wrapper)
- Any changed status applies through the setter
"""

import asyncio
import contextlib

import pytest
from hassette_wire import ResourceStatus

from hassette.exceptions import FatalError, ResourceFailedError
from hassette.resources.lifecycle import (
    cancel,
    handle_crash,
    handle_failed,
    handle_running,
    handle_starting,
    start,
)
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.conftest import ConcreteResource
from tests.unit.resources.lifecycle.conftest import make_running_simple_service


def make_running_resource() -> ConcreteResource:
    """Build a `ConcreteResource` with `_status` set directly to RUNNING, bypassing the setter."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.RUNNING
    return resource


async def test_force_terminal_sets_stopped():
    """_force_terminal() on a RUNNING resource leaves it STOPPED."""
    resource = make_running_resource()

    resource._force_terminal()

    assert resource.status == ResourceStatus.STOPPED


async def test_same_state_no_transition():
    """handle_running() when already RUNNING returns early — idempotency preserved, previous_status unchanged."""
    resource = make_running_resource()
    resource._previous_status = ResourceStatus.STARTING

    await handle_running(resource)

    assert resource.status == ResourceStatus.RUNNING
    assert resource._previous_status == ResourceStatus.STARTING


async def test_same_state_setter_no_raise():
    """Direct same-state assignment via setter should not raise or re-validate."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.RUNNING
    resource._previous_status = ResourceStatus.STARTING

    resource.status = ResourceStatus.RUNNING

    assert resource.status == ResourceStatus.RUNNING
    assert resource._previous_status == ResourceStatus.STARTING


async def test_shutdown_sets_stopping_before_hooks():
    """Resource.shutdown() must set STOPPING before on_shutdown hook runs."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)

    # Set to RUNNING so the transition RUNNING→STOPPING is valid
    resource._status = ResourceStatus.RUNNING

    status_in_hook: list[ResourceStatus] = []

    async def _on_shutdown_spy() -> None:
        status_in_hook.append(resource.status)

    resource.on_shutdown = _on_shutdown_spy  # pyright: ignore[reportAttributeAccessIssue]

    await resource.shutdown()

    assert status_in_hook, "on_shutdown hook was never called"
    assert status_in_hook[0] == ResourceStatus.STOPPING, (
        f"Expected STOPPING during on_shutdown hook, got {status_in_hook[0]}"
    )
    assert resource.status == ResourceStatus.STOPPED, f"Expected STOPPED after shutdown, got {resource.status}"


async def test_service_shutdown_sets_stopping_before_hooks():
    """Service.shutdown() must set STOPPING before before_shutdown hook runs.

    For Service, on_shutdown runs after the serve task completes (which calls
    handle_stop → STOPPING→STOPPED). The observable STOPPING point is before_shutdown,
    which fires before the serve task is cancelled.
    """
    svc = await make_running_simple_service()

    status_in_hook: list[ResourceStatus] = []

    async def _before_shutdown_spy() -> None:
        status_in_hook.append(svc.status)

    svc.before_shutdown = _before_shutdown_spy  # pyright: ignore[reportAttributeAccessIssue]

    await svc.shutdown()

    assert status_in_hook, "before_shutdown hook was never called"
    assert status_in_hook[0] == ResourceStatus.STOPPING, (
        f"Expected STOPPING during before_shutdown hook, got {status_in_hook[0]}"
    )
    assert svc.status == ResourceStatus.STOPPED, f"Expected STOPPED after shutdown, got {svc.status}"


async def test_shutdown_stopping_then_stopped_sequence():
    """Full transition sequence: RUNNING → STOPPING → STOPPED via shutdown()."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)

    resource._status = ResourceStatus.RUNNING
    seen_statuses: list[ResourceStatus] = []

    # Monkey-patch status setter to capture all transitions
    original_setter = type(resource).status.fset
    assert original_setter is not None

    def _capturing_setter(self, value: ResourceStatus) -> None:
        seen_statuses.append(value)
        original_setter(self, value)

    type(resource).status = property(type(resource).status.fget, _capturing_setter)  # pyright: ignore[reportAttributeAccessIssue]
    try:
        await resource.shutdown()
    finally:
        # Restore original setter
        type(resource).status = property(type(resource).status.fget, original_setter)  # pyright: ignore[reportAttributeAccessIssue]

    assert ResourceStatus.STOPPING in seen_statuses, f"STOPPING not seen; transitions: {seen_statuses}"
    stopping_idx = seen_statuses.index(ResourceStatus.STOPPING)
    stopped_idx = next((i for i, s in enumerate(seen_statuses) if s == ResourceStatus.STOPPED), None)
    assert stopped_idx is not None, "STOPPED not seen"
    assert stopping_idx < stopped_idx, "STOPPING must precede STOPPED"


async def test_running_to_stopped_direct_is_valid():
    """RUNNING → STOPPED is valid for natural service completion (_serve_wrapper normal return)."""
    resource = make_running_resource()

    resource.status = ResourceStatus.STOPPED
    assert resource.status == ResourceStatus.STOPPED


async def test_setter_applies_any_transition():
    """Any changed status applies through the setter and records the prior status."""
    resource = make_running_resource()

    resource.status = ResourceStatus.NOT_STARTED

    assert resource.status == ResourceStatus.NOT_STARTED
    assert resource._previous_status == ResourceStatus.RUNNING


async def test_handle_failed_on_stopped_resource_is_noop():
    """handle_failed() on an already-stopped resource is a no-op.

    Regression for #1059. A late failure arriving after teardown completed — such as a
    submit-after-shutdown ``RuntimeError("cannot schedule new futures after shutdown")`` — must
    not move a STOPPED resource to FAILED, so handle_failed() leaves the status unchanged.
    """
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.STOPPED

    # Must not raise, must not move off the terminal state, and must not report.
    await handle_failed(resource, RuntimeError("cannot schedule new futures after shutdown"))

    assert resource.status == ResourceStatus.STOPPED
    hassette.report_failure.assert_not_called()


async def test_handle_crash_on_stopped_resource_is_noop():
    """handle_crash() on an already-stopped resource is a no-op.

    Regression for #5437. Shutdown stops waiting for ``serve()`` when its bound ends, so a ``FatalError`` can
    arrive after the service is STOPPED. It must not move the service to CRASHED.
    """
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.STOPPED

    await handle_crash(resource, FatalError("raised after shutdown"))

    assert resource.status == ResourceStatus.STOPPED
    assert resource.status_error is None
    hassette.record_service_status.assert_not_called()
    hassette.send_event.assert_not_called()


@pytest.mark.parametrize("exc", [RuntimeError("boom"), asyncio.CancelledError()], ids=["failure", "cancellation"])
async def test_handle_failed_only_transitions_and_never_reports(exc: BaseException):
    """The caller that absorbs a failure reports it; the transition never does (spec 171 D2)."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.RUNNING

    await handle_failed(resource, exc)

    assert resource.status == ResourceStatus.FAILED
    hassette.report_failure.assert_not_called()


async def test_handle_crash_only_transitions_and_never_reports():
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.RUNNING

    await handle_crash(resource, RuntimeError("fatal"))

    assert resource.status == ResourceStatus.CRASHED
    hassette.report_failure.assert_not_called()


async def test_handle_failed_idempotent_when_already_failed():
    """handle_failed() when already FAILED returns early without re-emitting."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.FAILED

    await handle_failed(resource, RuntimeError("second failure"))

    assert resource.status == ResourceStatus.FAILED
    hassette.send_event.assert_not_called()


async def test_handle_starting_idempotent_when_already_starting():
    """handle_starting() when already STARTING returns early without re-emitting."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.STARTING

    await handle_starting(resource)

    assert resource.status == ResourceStatus.STARTING
    hassette.send_event.assert_not_called()


async def test_handle_crash_idempotent_when_already_crashed():
    """handle_crash() when already CRASHED returns early without re-emitting."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    resource._status = ResourceStatus.CRASHED

    await handle_crash(resource, RuntimeError("second crash"))

    assert resource.status == ResourceStatus.CRASHED
    hassette.send_event.assert_not_called()


async def test_start_idempotent_when_task_running():
    """start() joins an attempt that is already running, whether or not it has had its first turn."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def _gated_on_initialize() -> None:
        entered.set()
        await release.wait()

    resource.on_initialize = _gated_on_initialize  # pyright: ignore[reportAttributeAccessIssue]

    first_task = start(resource)
    assert resource._init_task is first_task
    assert start(resource) is first_task, "joined before its first turn"

    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert start(resource) is first_task
    assert resource._init_task is first_task

    release.set()
    await first_task
    await resource.shutdown()


async def test_start_joins_completed_initialization():
    """start() and initialize() after a successful attempt join it instead of re-initializing."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    calls = 0

    async def _counting_on_initialize() -> None:
        nonlocal calls
        calls += 1

    resource.on_initialize = _counting_on_initialize  # pyright: ignore[reportAttributeAccessIssue]

    first = start(resource)
    await first
    first_task = resource._init_task

    second = start(resource)
    assert second is first_task
    await resource.initialize()

    assert calls == 1
    assert resource._init_task is first_task
    await resource.shutdown()


async def test_start_after_failed_first_attempt_reinitializes():
    """A failed attempt is not current: the next start() runs a new attempt instead of joining it."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    calls = 0

    async def _failing_then_ok() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")

    resource.on_initialize = _failing_then_ok  # pyright: ignore[reportAttributeAccessIssue]

    first = start(resource)
    with pytest.raises(ResourceFailedError):
        await first
    failed_task = resource._init_task
    assert failed_task is not None
    assert failed_task.done()
    assert resource.status == ResourceStatus.FAILED

    second = start(resource)
    await asyncio.wait_for(second, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert calls == 2
    assert resource._init_task is not failed_task
    await resource.shutdown()


async def test_start_after_cancelled_first_attempt_reinitializes():
    """A cancelled attempt is not current: the next start() runs a new attempt instead of joining it."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)
    calls = 0
    entered = asyncio.Event()

    async def _blocking_then_ok() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await asyncio.Event().wait()

    resource.on_initialize = _blocking_then_ok  # pyright: ignore[reportAttributeAccessIssue]

    start(resource)
    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    cancelled_task = resource._init_task
    assert cancelled_task is not None
    cancel(resource)
    with contextlib.suppress(asyncio.CancelledError):
        await cancelled_task
    assert cancelled_task.cancelled()

    second = start(resource)
    await asyncio.wait_for(second, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert calls == 2
    assert resource._init_task is not cancelled_task
    await resource.shutdown()


async def test_start_on_running_service_keeps_serve_task():
    """A second start() on a running Service does not spawn a second serve() task."""
    svc = await make_running_simple_service()
    serve_task = svc._serve_task
    assert serve_task is not None

    joined = start(svc)
    await joined

    assert svc._serve_task is serve_task
    assert not serve_task.done()
    await svc.shutdown()


async def test_start_off_the_loop_thread_raises_and_creates_no_attempt():
    resource = ConcreteResource(make_mock_hassette(sealed=False))

    with pytest.raises(RuntimeError, match=r"start\(\) was called off the event loop thread"):
        await asyncio.to_thread(start, resource)

    assert resource._init_task is None


async def test_cancel_off_the_loop_thread_raises_and_leaves_the_attempt_running():
    resource = ConcreteResource(make_mock_hassette(sealed=False))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _gated_on_initialize() -> None:
        entered.set()
        await release.wait()

    resource.on_initialize = _gated_on_initialize  # pyright: ignore[reportAttributeAccessIssue]
    attempt = start(resource)
    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    with pytest.raises(RuntimeError, match=r"cancel\(\) was called off the event loop thread"):
        await asyncio.to_thread(cancel, resource)
    assert not attempt.done()
    assert attempt.cancelling() == 0

    release.set()
    await asyncio.wait_for(attempt, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert resource.status == ResourceStatus.RUNNING
    await resource.shutdown()


async def test_start_runs_when_no_loop_thread_is_recorded_yet():
    """``loop_thread_id`` is ``None`` until ``run_forever()`` records it, which doesn't make the caller off-thread."""
    hassette = make_mock_hassette(sealed=False)
    hassette.loop_thread_id = None
    resource = ConcreteResource(hassette)

    await asyncio.wait_for(start(resource), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert resource.status == ResourceStatus.RUNNING
    await resource.shutdown()


async def test_cancel_cancels_running_task():
    """cancel() requests cancellation of a running init task."""
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette)

    entered = asyncio.Event()

    async def _gated_on_initialize() -> None:
        entered.set()
        await asyncio.Event().wait()  # block forever until cancelled

    resource.on_initialize = _gated_on_initialize  # pyright: ignore[reportAttributeAccessIssue]

    start(resource)
    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert resource._init_task is not None
    assert not resource._init_task.done()

    cancel(resource)
    assert resource._init_task.cancelling() > 0

    with contextlib.suppress(asyncio.CancelledError):
        await resource._init_task


async def test_cancel_in_the_same_turn_as_start_stops_it_before_it_runs():
    """cancel() right after start(), with no await between, stops the attempt before any of it runs."""
    resource = ConcreteResource(make_mock_hassette(sealed=False))

    attempt = start(resource)
    cancel(resource)

    with pytest.raises(asyncio.CancelledError):
        await attempt
    assert resource.status == ResourceStatus.NOT_STARTED


async def test_wait_ready_with_timeout_raises_when_not_ready():
    """wait_ready() with a timeout raises TimeoutError when readiness never arrives."""
    resource = make_running_resource()

    with pytest.raises(TimeoutError):
        await resource.wait_ready(timeout=0.01)


async def test_wait_ready_with_timeout_returns_when_ready():
    """wait_ready() with a timeout returns as soon as the resource is ready."""
    resource = make_running_resource()
    resource.ready_event.set()

    await resource.wait_ready(timeout=HANG_GUARD_TIMEOUT_SECONDS)
