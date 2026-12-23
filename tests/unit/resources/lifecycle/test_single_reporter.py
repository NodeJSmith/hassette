"""Each lifecycle failure path has exactly one reporter (spec 171 D7, spec 172).

Each test drives one path and pins exactly one ERROR record (across every logger, including asyncio's
"exception was never retrieved") and one failure-sink entry. A path with two reporters fails here as a
duplicate; one with none fails as zero. The front doors raise an already-reported ``ResourceFailedError``,
and a site that absorbs one logs a single WARNING naming the failed resource (spec 172 D3).
"""

import asyncio
import gc
import logging
import threading
from collections.abc import Iterator
from typing import Any, ClassVar
from unittest.mock import AsyncMock

import pytest
from hassette_wire import ResourceStatus

from hassette.core.service_failure import route_service_failure
from hassette.exceptions import FatalError, LifecycleReentryError, ResourceFailedError, RestartRefusedError
from hassette.resources import lifecycle
from hassette.resources.base import Resource
from hassette.resources.lifecycle import start
from hassette.resources.service import Service
from hassette.resources.shutdown_outcome import ShutdownOutcome, ShutdownResult, incomplete_outcome
from hassette.task_bucket import install_loop_hooks
from hassette.task_bucket.task_bucket import make_exception_handler
from hassette.testing import wait_for
from hassette.types.enums import ResourceRole
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.conftest import ConcreteResource

from .conftest import ShutdownCounter, SimpleService

Report = tuple[Resource, BaseException]


@pytest.fixture
async def hassette() -> AsyncMock:
    """Built inside the running loop, so cross-thread ``start()`` can re-dispatch onto it."""
    return make_mock_hassette(sealed=False)


@pytest.fixture
def sink(hassette: AsyncMock) -> list[Report]:
    reports: list[Report] = []
    hassette.failure_sink = lambda owner, exc: reports.append((owner, exc))
    return reports


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Every record at DEBUG and above; read ``.records`` at assertion time (pytest swaps the list per phase)."""
    with caplog.at_level(logging.DEBUG):
        yield caplog


async def settle_and_collect() -> None:
    """Let done-callbacks run, then collect garbage so an unretrieved task exception would log now.

    Three turns cover the deepest chain here: a task ends, its done-callbacks run, and a joiner shielding it
    ends and runs its own.
    """
    for _ in range(3):
        await asyncio.sleep(0)
    gc.collect()
    await asyncio.sleep(0)


def errors(logs: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in logs.records if record.levelno >= logging.ERROR]


async def assert_reported_once(
    logs: pytest.LogCaptureFixture, sink: list[Report], owner: Resource, message: str
) -> BaseException:
    await settle_and_collect()
    found = errors(logs)
    assert len(found) == 1, [f"{r.name}: {r.getMessage()}" for r in found]
    assert message in found[0].getMessage()
    assert found[0].exc_info is not None, "the one ERROR carries the traceback"
    assert len(sink) == 1, sink
    reported_owner, exc = sink[0]
    assert reported_owner is owner
    return exc


class FailingHookResource(ConcreteResource):
    async def on_initialize(self) -> None:
        raise RuntimeError("hook boom")


class FailingHookAppRoleResource(FailingHookResource):
    role = ResourceRole.APP


class HookAbort(BaseException):
    """A non-``Exception`` failure that isn't cancellation, like pytest's ``Failed``."""


class AbortingHookResource(ConcreteResource):
    async def on_initialize(self) -> None:
        raise HookAbort("hook abort")


class AbortingHookService(Service):
    required = False

    async def on_initialize(self) -> None:
        raise HookAbort("hook abort")

    async def serve(self) -> None:
        await asyncio.Event().wait()


class MissingDependencyResource(ConcreteResource):
    depends_on: ClassVar[list[type[Resource]]] = [ShutdownCounter]


class FailingHookService(Service):
    required = False

    async def on_initialize(self) -> None:
        raise RuntimeError("hook boom")

    async def serve(self) -> None:
        await asyncio.Event().wait()


class FailingServeService(Service):
    required = False

    async def serve(self) -> None:
        raise RuntimeError("serve boom")


class ReenteringInitResource(ConcreteResource):
    async def on_initialize(self) -> None:
        await self.initialize()


class ReenteringShutdownResource(ConcreteResource):
    async def on_shutdown(self) -> None:
        await self.shutdown()


class RaisingShutdownHookResource(ConcreteResource):
    async def on_shutdown(self) -> None:
        raise RuntimeError("shutdown hook boom")


class RaisingShutdownHookService(SimpleService):
    required = False

    async def on_shutdown(self) -> None:
        raise RuntimeError("shutdown hook boom")


class RaisingBodyResource(ConcreteResource):
    async def _shutdown_body(self) -> ShutdownOutcome:
        raise RuntimeError("body boom")


class LateFailingBodyResource(ConcreteResource):
    """A shutdown body that ignores its cancellation and raises after its coordinator walked away."""

    release: asyncio.Event
    entered: asyncio.Event

    async def _shutdown_body(self) -> ShutdownOutcome:
        while not self.release.is_set():
            try:
                self.entered.set()
                await self.release.wait()
            except asyncio.CancelledError:  # noqa: ASYNC103 — ignoring cancellation is what this body tests
                continue  # noqa: ASYNC104
        raise RuntimeError("late body boom")


def send_event_failing_for(resource: Resource, status: ResourceStatus) -> Any:
    """A ``send_event`` side effect that raises only on ``resource``'s ``status`` event (matched by class name)."""

    async def send(event: Any) -> None:
        data = event.payload.data
        if data.resource_name == resource.class_name and data.status == status:
            raise RuntimeError("send boom")

    return send


async def start_then_shut_down(resource: Resource) -> ShutdownOutcome:
    """Initialize ``resource``, then shut it down, returning the shutdown's outcome."""
    await resource.initialize()
    return await resource.shutdown()


@pytest.mark.parametrize("cls", [FailingHookResource, FailingHookService], ids=["resource", "service"])
async def test_hook_failure_through_initialize(hassette, sink, logs, cls) -> None:
    resource = cls(hassette)

    with pytest.raises(ResourceFailedError, match="hook boom"):
        await resource.initialize()

    await assert_reported_once(logs, sink, resource, "hook boom")
    assert resource.status == ResourceStatus.FAILED


async def test_hook_failure_through_start(hassette, sink, logs) -> None:
    resource = FailingHookResource(hassette)

    start(resource)
    await wait_for(lambda: resource._pending_start_task is None, desc="start joiner settled")

    await assert_reported_once(logs, sink, resource, "hook boom")
    assert resource.status == ResourceStatus.FAILED


@pytest.mark.parametrize("cls", [AbortingHookResource, AbortingHookService], ids=["resource", "service"])
async def test_base_exception_hook_failure_through_start(hassette, sink, logs, cls) -> None:
    """A hook's non-``Exception`` failure is reported even when nothing awaits the attempt."""
    resource = cls(hassette)

    start(resource)
    await wait_for(lambda: resource._pending_start_task is None, desc="start joiner settled")

    exc = await assert_reported_once(logs, sink, resource, "hook abort")
    assert isinstance(exc, HookAbort)


@pytest.mark.parametrize("cls", [AbortingHookResource, AbortingHookService], ids=["resource", "service"])
async def test_base_exception_hook_failure_through_initialize_propagates_unwrapped(hassette, sink, logs, cls) -> None:
    resource = cls(hassette)

    with pytest.raises(HookAbort):
        await resource.initialize()

    await assert_reported_once(logs, sink, resource, "hook abort")


async def test_hook_failure_of_an_app_role_resource_through_start(hassette, sink, logs) -> None:
    """``start(app)`` outside ``initialize_instances()`` (as ``AppTestHarness`` does) reports the failure once."""
    resource = FailingHookAppRoleResource(hassette)

    start(resource)
    await wait_for(lambda: resource._pending_start_task is None, desc="start joiner settled")

    await assert_reported_once(logs, sink, resource, "hook boom")


async def assert_reported_separately(
    logs: pytest.LogCaptureFixture, sink: list[Report], expected: list[tuple[Resource, str]]
) -> None:
    """Each expected ``(owner, message)`` failure has one ERROR with its traceback and one sink entry, in order."""
    await settle_and_collect()
    found = errors(logs)
    assert len(found) == len(expected), [f"{r.name}: {r.getMessage()}" for r in found]
    assert len(sink) == len(expected), sink
    for record, (reported_owner, exc), (owner, message) in zip(found, sink, expected, strict=True):
        assert message in record.getMessage()
        assert record.exc_info is not None, "each ERROR carries its traceback"
        assert reported_owner is owner
        assert message in str(exc)


async def test_a_failing_failed_event_send_is_reported_on_its_own(hassette, sink, logs) -> None:
    """A FAILED send that raises gets its own report, and the original still leaves ``initialize()``."""
    resource = MissingDependencyResource(hassette)
    hassette.send_event.side_effect = send_event_failing_for(resource, ResourceStatus.FAILED)

    with pytest.raises(ResourceFailedError, match="no matching child"):
        await resource.initialize()

    await assert_reported_separately(logs, sink, [(resource, "no matching child"), (resource, "send boom")])
    assert resource.status == ResourceStatus.FAILED


async def test_a_failing_failed_event_send_in_the_child_loop_is_reported_on_its_own(hassette, sink, logs) -> None:
    """The parent's FAILED send raising after a child failure is reported, and the child's exception propagates."""
    parent = ConcreteResource(hassette)
    child = parent.add_child(FailingHookResource)
    hassette.send_event.side_effect = send_event_failing_for(parent, ResourceStatus.FAILED)

    with pytest.raises(ResourceFailedError, match="hook boom"):
        await parent.initialize()

    await assert_reported_separately(logs, sink, [(child, "hook boom"), (parent, "send boom")])
    assert parent.status == ResourceStatus.FAILED


async def test_dependency_wait_failure(hassette, sink, logs) -> None:
    resource = MissingDependencyResource(hassette)

    with pytest.raises(ResourceFailedError, match="no matching child"):
        await resource.initialize()

    await assert_reported_once(logs, sink, resource, "no matching child")
    assert resource.status == ResourceStatus.FAILED


async def test_child_init_failure_is_reported_by_the_child_and_named_by_the_parent(hassette, sink, logs) -> None:
    parent = ConcreteResource(hassette)
    child = parent.add_child(FailingHookResource)

    with pytest.raises(ResourceFailedError, match="hook boom"):
        await parent.initialize()

    await assert_reported_once(logs, sink, child, "hook boom")
    warnings = [r for r in logs.records if r.levelno == logging.WARNING and r.name == parent.lifecycle_logger.name]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert child.unique_name in warnings[0].getMessage()
    assert warnings[0].exc_info is None, "the parent doesn't repeat the child's traceback"
    assert parent.status == ResourceStatus.FAILED
    assert child.status == ResourceStatus.FAILED


async def test_post_loop_handle_running_failure(hassette, sink, logs) -> None:
    resource = ConcreteResource(hassette)
    hassette.send_event.side_effect = send_event_failing_for(resource, ResourceStatus.RUNNING)

    with pytest.raises(ResourceFailedError, match="send boom"):
        await resource.initialize()

    await assert_reported_once(logs, sink, resource, "send boom")
    assert resource.status == ResourceStatus.FAILED


async def test_post_loop_serve_spawn_failure(hassette, sink, logs, monkeypatch: pytest.MonkeyPatch) -> None:
    service = SimpleService(hassette)

    def refuse_spawn(coro: Any, **_kwargs: Any) -> None:
        coro.close()
        raise RuntimeError("spawn boom")

    monkeypatch.setattr(service.task_bucket, "spawn", refuse_spawn)

    with pytest.raises(ResourceFailedError, match="spawn boom"):
        await service.initialize()

    await assert_reported_once(logs, sink, service, "spawn boom")
    assert service.status == ResourceStatus.FAILED


async def test_serve_failure(hassette, sink, logs) -> None:
    hassette.fatal_shutdown_reason = None
    hassette.report_service_failure = lambda service, exc: route_service_failure(hassette, service, exc)
    service = FailingServeService(hassette)

    await service.initialize()
    await wait_for(lambda: service.status == ResourceStatus.FAILED, desc="serve failure recorded")

    await assert_reported_once(logs, sink, service, "serve boom")


class FatalServeService(Service):
    required = False

    async def serve(self) -> None:
        raise FatalError("fatal boom")


async def test_a_failing_crashed_event_send_is_reported_on_its_own(hassette, sink, logs) -> None:
    """``handle_crash()``'s CRASHED send raising is reported separately from the fatal serve failure."""
    hassette.report_service_failure = lambda service, exc: hassette.report_failure(service, exc)
    service = FatalServeService(hassette)
    hassette.send_event.side_effect = send_event_failing_for(service, ResourceStatus.CRASHED)

    await service.initialize()
    await wait_for(lambda: service.status == ResourceStatus.CRASHED, desc="crash recorded")

    await assert_reported_separately(logs, sink, [(service, "fatal boom"), (service, "send boom")])


async def test_shutdown_body_failure(hassette, sink, logs) -> None:
    resource = RaisingBodyResource(hassette)
    outcome = await start_then_shut_down(resource)

    assert outcome.result is ShutdownResult.INCOMPLETE
    await assert_reported_once(logs, sink, resource, "body boom")


async def test_shutdown_hook_failure(hassette, sink, logs) -> None:
    resource = RaisingShutdownHookResource(hassette)
    await start_then_shut_down(resource)

    await assert_reported_once(logs, sink, resource, "shutdown hook boom")
    assert resource.status == ResourceStatus.STOPPED


async def test_shutdown_hook_failure_of_a_service_after_its_serve_wrapper_stopped(hassette, sink, logs) -> None:
    """A Service's last shutdown hooks run after its serve wrapper set STOPPED; ``run_hooks`` still reports."""
    service = RaisingShutdownHookService(hassette)
    await service.initialize()
    await wait_for(lambda: service.status == ResourceStatus.RUNNING, desc="service running")

    await service.shutdown()

    await assert_reported_once(logs, sink, service, "shutdown hook boom")
    assert service.status == ResourceStatus.STOPPED


async def test_shutdown_body_failure_of_a_child(hassette, sink, logs) -> None:
    """The parent's ``shutdown_batch()`` receives the child's outcome and doesn't report anything itself."""
    parent = ConcreteResource(hassette)
    child = parent.add_child(RaisingBodyResource)
    await parent.initialize()

    await parent.shutdown()

    await assert_reported_once(logs, sink, child, "body boom")


def raise_from_request_shutdown(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("coordinator boom")


async def test_shutdown_coordinator_failure(hassette, sink, logs, monkeypatch: pytest.MonkeyPatch) -> None:
    resource = ConcreteResource(hassette)
    await resource.initialize()
    monkeypatch.setattr(lifecycle, "request_shutdown", raise_from_request_shutdown)

    with pytest.raises(ResourceFailedError, match="coordinator boom") as caught:
        await resource.shutdown()

    assert caught.value.operation == "shutdown"
    await assert_reported_once(logs, sink, resource, "coordinator boom")
    assert resource.shutdown_outcome is not None
    assert resource.shutdown_outcome.result is ShutdownResult.INCOMPLETE


async def test_shutdown_coordinator_failure_of_a_child(hassette, sink, logs, monkeypatch: pytest.MonkeyPatch) -> None:
    """A child's ``shutdown()`` that raises is reported by the child's coordinator, not by the parent's batch."""
    parent = ConcreteResource(hassette)
    child = parent.add_child(ConcreteResource)
    await parent.initialize()
    original = lifecycle.request_shutdown

    def fail_for_child(resource: Any, *args: Any, **kwargs: Any) -> None:
        if resource is child:
            raise RuntimeError("coordinator boom")
        original(resource, *args, **kwargs)

    monkeypatch.setattr(lifecycle, "request_shutdown", fail_for_child)

    outcome = await parent.shutdown()

    assert outcome.result is ShutdownResult.INCOMPLETE
    await assert_reported_once(logs, sink, child, "coordinator boom")


async def test_body_failure_after_walk_away(hassette, sink, logs) -> None:
    resource = LateFailingBodyResource(hassette)
    resource.release, resource.entered = asyncio.Event(), asyncio.Event()
    await resource.initialize()
    shutdown = asyncio.create_task(resource.shutdown())
    await resource.entered.wait()

    resource._force_terminal()
    outcome = await shutdown
    assert outcome.result is ShutdownResult.INCOMPLETE
    await settle_and_collect()
    assert errors(logs) == [], "nothing has failed yet: the body is still running"

    body_task = resource._shutdown_body_task
    assert body_task is not None
    resource.release.set()
    await asyncio.wait([body_task])

    await assert_reported_once(logs, sink, resource, "late body boom")


async def test_restart_refusal_from_start(hassette, sink, logs) -> None:
    resource = ConcreteResource(hassette)
    resource._shutdown_outcome = incomplete_outcome("left running")

    with pytest.raises(ResourceFailedError) as caught:
        start(resource)

    assert isinstance(caught.value.original, RestartRefusedError)

    await assert_reported_once(logs, sink, resource, "RestartRefusedError")


async def test_restart_refusal_from_initialize(hassette, sink, logs) -> None:
    resource = ConcreteResource(hassette)
    resource._shutdown_outcome = incomplete_outcome("left running")

    with pytest.raises(ResourceFailedError) as caught:
        await resource.initialize()

    assert isinstance(caught.value.original, RestartRefusedError)

    await assert_reported_once(logs, sink, resource, "RestartRefusedError")


def call_start_from_worker_thread(resource: Resource) -> None:
    thread = threading.Thread(target=start, args=(resource,))
    thread.start()
    thread.join(timeout=5.0)
    assert not thread.is_alive()


async def test_cross_thread_start_refusal(hassette, sink, logs) -> None:
    resource = ConcreteResource(hassette)
    resource._shutdown_outcome = incomplete_outcome("left running")

    call_start_from_worker_thread(resource)
    await wait_for(lambda: bool(sink), desc="refusal reported on the loop thread")

    await assert_reported_once(logs, sink, resource, "RestartRefusedError")


async def test_cross_thread_start_init_failure(hassette, sink, logs) -> None:
    resource = FailingHookResource(hassette)

    call_start_from_worker_thread(resource)
    await wait_for(lambda: resource.status == ResourceStatus.FAILED, desc="attempt failed")
    await wait_for(lambda: resource._pending_start_task is None, desc="start joiner settled")

    await assert_reported_once(logs, sink, resource, "hook boom")


async def test_init_hook_reentering_its_own_front_door(hassette, sink, logs) -> None:
    resource = ReenteringInitResource(hassette)

    with pytest.raises(ResourceFailedError) as caught:
        await resource.initialize()

    assert isinstance(caught.value.original, LifecycleReentryError)

    await assert_reported_once(logs, sink, resource, "LifecycleReentryError")
    assert resource.status == ResourceStatus.FAILED


async def test_shutdown_hook_reentering_its_own_front_door(hassette, sink, logs) -> None:
    resource = ReenteringShutdownResource(hassette)
    outcome = await start_then_shut_down(resource)

    assert outcome.result is ShutdownResult.FAILED
    await assert_reported_once(logs, sink, resource, "LifecycleReentryError")


def assert_one_warning_naming(logs: pytest.LogCaptureFixture, owner: Resource, failed: Resource) -> None:
    """``owner`` logged exactly one WARNING naming ``failed``, without a traceback (spec 172 D3)."""
    found = [r for r in logs.records if r.levelno == logging.WARNING and r.name == owner.lifecycle_logger.name]
    assert len(found) == 1, [r.getMessage() for r in found]
    assert failed.unique_name in found[0].getMessage()
    assert found[0].exc_info is None, "an already-reported failure isn't logged with its traceback again"


class AwaitsOtherResourceInHook(ConcreteResource):
    """A resource whose ``on_initialize()`` awaits another resource's ``initialize()`` front door."""

    other: Resource

    async def on_initialize(self) -> None:
        await self.other.initialize()


async def test_hook_awaiting_another_resources_initialize(hassette, sink, logs) -> None:
    """The awaited resource reports its own failure; the awaiting one logs one WARNING naming it."""
    other = FailingHookResource(hassette)
    resource = AwaitsOtherResourceInHook(hassette)
    resource.other = other

    with pytest.raises(ResourceFailedError, match="hook boom") as caught:
        await resource.initialize()

    await assert_reported_once(logs, sink, other, "hook boom")
    assert_one_warning_naming(logs, resource, other)
    assert caught.value.resource_name == resource.unique_name
    assert isinstance(caught.value.original, RuntimeError)
    assert resource.status == ResourceStatus.FAILED


async def test_initialize_spawned_into_a_task_bucket(hassette, sink, logs) -> None:
    """A spawned ``initialize()`` nobody awaits reaches the bucket's exception handler as the type: one WARNING."""
    loop = asyncio.get_running_loop()
    install_loop_hooks(loop)  # spawn() admits its task to the bucket through the loop's task factory
    owner = ConcreteResource(hassette)
    other = FailingHookResource(hassette)
    previous = loop.get_exception_handler()
    loop.set_exception_handler(make_exception_handler(previous))
    try:
        task = owner.task_bucket.spawn(other.initialize(), name="spawned-initialize")
        await asyncio.wait([task])
        del task  # drop the last reference, so collection hands the unretrieved exception to the handler
        await assert_reported_once(logs, sink, other, "hook boom")
    finally:
        loop.set_exception_handler(previous)

    assert_one_warning_naming(logs, owner, other)


class AwaitsOtherResourceShutdownInHook(ConcreteResource):
    """A resource whose ``on_shutdown()`` awaits another resource's ``shutdown()``."""

    other: Resource

    async def on_shutdown(self) -> None:
        await self.other.shutdown()


async def test_shutdown_hook_awaiting_a_failing_shutdown(hassette, sink, logs, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shutdown hook that awaits a failing coordinator logs one WARNING; the hook outcome names the root type."""
    other = ConcreteResource(hassette)
    resource = AwaitsOtherResourceShutdownInHook(hassette)
    resource.other = other
    await other.initialize()
    await resource.initialize()
    original = lifecycle.request_shutdown

    def fail_for_other(target: Any, *args: Any, **kwargs: Any) -> None:
        if target is other:
            raise RuntimeError("coordinator boom")
        original(target, *args, **kwargs)

    monkeypatch.setattr(lifecycle, "request_shutdown", fail_for_other)

    outcome = await resource.shutdown()

    await assert_reported_once(logs, sink, other, "coordinator boom")
    assert_one_warning_naming(logs, resource, other)
    assert outcome.result is ShutdownResult.FAILED
    assert outcome.reason is not None
    assert "RuntimeError" in outcome.reason, "the outcome reason names the root exception, not the wrapper"


async def test_hook_awaiting_a_refused_restart(hassette, sink, logs) -> None:
    """The refusal is reported once at ERROR by the refused resource; the awaiting one logs a WARNING (D5)."""
    other = ConcreteResource(hassette)
    other._shutdown_outcome = incomplete_outcome("left running")
    resource = AwaitsOtherResourceInHook(hassette)
    resource.other = other

    with pytest.raises(ResourceFailedError) as caught:
        await resource.initialize()

    await assert_reported_once(logs, sink, other, "RestartRefusedError")
    assert_one_warning_naming(logs, resource, other)
    assert isinstance(caught.value.original, RestartRefusedError)


class FatalHookResource(ConcreteResource):
    async def on_initialize(self) -> None:
        raise FatalError("fatal hook boom")


class ServeAwaitsOtherResource(Service):
    required = False
    other: Resource

    async def serve(self) -> None:
        await self.other.initialize()


async def test_serve_awaiting_a_front_door_that_failed_with_a_fatal_error_ends_failed(hassette, sink, logs) -> None:
    """A FatalError behind a front door arrives as ResourceFailedError, so the service ends FAILED (D7)."""
    hassette.report_service_failure = lambda service, exc: hassette.report_failure(service, exc)
    other = FatalHookResource(hassette)
    service = ServeAwaitsOtherResource(hassette)
    service.other = other

    await service.initialize()
    await wait_for(lambda: service.status == ResourceStatus.FAILED, desc="serve failure recorded")

    await assert_reported_once(logs, sink, other, "fatal hook boom")
    assert_one_warning_naming(logs, service, other)
    assert service.status == ResourceStatus.FAILED, "not CRASHED: the FatalError is the wrapper's original"
