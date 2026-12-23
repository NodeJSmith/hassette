"""The task-cancel shutdown stage with no sealing (spec 170 D10).

The stage cancels until the bucket is empty, so work created while it runs is swept instead of refused; the
stage-finished flag is set only after it (not during the shutdown hooks) or by ``_force_terminal()``; a task that
arrives after the flag is cancelled at admission; and the next accepted initialization only clears the flag.
"""

import asyncio
import logging

import pytest

from hassette.task_bucket import TaskBucket, install_loop_hooks
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette
from tests.support.task_buckets import LATE_ARRIVAL_MESSAGE
from tests.unit.resources.conftest import ConcreteResource


@pytest.fixture(autouse=True)
async def loop_hooks() -> None:
    """Install the bucket-tracking loop hooks, as ``Hassette`` does; ``spawn()`` registers through the factory."""
    install_loop_hooks(asyncio.get_running_loop())


class HookObservingResource(ConcreteResource):
    """Records the bucket's flag while its shutdown hook runs, and starts a task there."""

    seen_during_hook: list[bool]

    async def on_shutdown(self) -> None:
        self.seen_during_hook.append(self.task_bucket.shutdown_stage_finished)
        hook_task = self.task_bucket.spawn(asyncio.sleep(0), name="hook-task")
        await hook_task


async def make_started(cls: type[ConcreteResource] = ConcreteResource) -> ConcreteResource:
    resource = cls(hassette=make_mock_hassette(sealed=False))
    await resource.initialize()
    return resource


async def test_work_created_during_the_cancel_stage_is_swept() -> None:
    resource = await make_started()
    bucket: TaskBucket = resource.task_bucket
    spawned_in_finally: list[asyncio.Task[None]] = []
    entered = asyncio.Event()

    async def respawns_on_cancel() -> None:
        entered.set()
        try:
            await asyncio.sleep(3600)
        finally:
            spawned_in_finally.append(bucket.spawn(asyncio.sleep(3600), name="created-while-cancelling"))

    first = bucket.spawn(respawns_on_cancel(), name="first")
    await entered.wait()

    outcome = await resource.shutdown()

    assert first.cancelled()
    [second] = spawned_in_finally
    assert second.cancelled()
    assert outcome.is_restart_safe is True
    assert bucket.shutdown_stage_finished is True


async def test_the_flag_is_unset_while_shutdown_hooks_run(caplog: pytest.LogCaptureFixture) -> None:
    resource = HookObservingResource(hassette=make_mock_hassette(sealed=False))
    resource.seen_during_hook = []
    await resource.initialize()

    with caplog.at_level(logging.WARNING):
        await resource.shutdown()

    assert resource.seen_during_hook == [False]
    assert LATE_ARRIVAL_MESSAGE not in caplog.text
    assert resource.task_bucket.shutdown_stage_finished is True


async def test_force_terminal_sets_the_flag() -> None:
    resource = await make_started()

    resource._force_terminal()

    assert resource.task_bucket.shutdown_stage_finished is True


async def test_a_late_task_never_runs_and_the_next_initialization_clears_the_flag() -> None:
    resource = await make_started()
    await resource.shutdown()
    ran: list[str] = []

    async def late_body() -> None:
        ran.append("late")

    late = resource.task_bucket.spawn(late_body(), name="late")
    await asyncio.wait([late], timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert late.cancelled()
    assert ran == []
    assert resource.task_bucket.shutdown_stage_finished is True

    await resource.initialize()

    assert resource.task_bucket.shutdown_stage_finished is False
    assert ran == []
    await resource.shutdown()


class SpawnsIntoParentOnShutdown(ConcreteResource):
    """A child whose shutdown hook starts a task in its parent's bucket, after the parent's stage finished."""

    late: list[asyncio.Task[None]]
    ran: list[str]

    async def on_shutdown(self) -> None:
        assert self.parent is not None

        async def body() -> None:
            self.ran.append("late-from-child")

        self.late.append(self.parent.task_bucket.spawn(body(), name="late-from-child"))


async def test_a_task_a_child_starts_in_the_finished_bucket_is_cancelled_before_it_runs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A task a child's shutdown hook starts in its parent's finished bucket is cancelled at admission.

    Its body never runs, so it can't outlive the parent's restart-safe outcome.
    """
    parent = ConcreteResource(hassette=make_mock_hassette(sealed=False))
    child = parent.add_child(SpawnsIntoParentOnShutdown)
    child.late = []
    child.ran = []
    await parent.initialize()

    with caplog.at_level(logging.WARNING):
        await parent.shutdown()
    [late] = child.late
    await asyncio.wait([late], timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert LATE_ARRIVAL_MESSAGE in caplog.text
    assert late.cancelled()
    assert child.ran == []
