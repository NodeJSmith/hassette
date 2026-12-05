"""The task-cancel shutdown stage with no sealing (spec 170 D10).

The stage cancels until the bucket is empty, so work created while it runs is swept instead of refused; the
stage-finished flag is set only after it (not during the shutdown hooks) or by ``_force_terminal()``; and the
next accepted initialization cancels work that arrived after the stop.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from unittest.mock import Mock

import pytest

from hassette.core.sync_executor import SyncExecutor
from hassette.task_bucket import TaskBucket, make_task_factory
from tests.support.mock_hassette import make_mock_hassette
from tests.support.task_buckets import LATE_ARRIVAL_MESSAGE
from tests.unit.resources.conftest import ConcreteResource


@pytest.fixture(autouse=True)
async def task_factory() -> AsyncIterator[None]:
    """Install the bucket-tracking task factory, as ``Hassette`` does; ``spawn()`` registers through it."""
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    root = TaskBucket(make_mock_hassette(), sync_executor=Mock(spec=SyncExecutor))
    loop.set_task_factory(make_task_factory(root))  # pyright: ignore[reportArgumentType]
    try:
        yield
    finally:
        loop.set_task_factory(previous)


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


async def test_the_next_initialization_cancels_late_arrivals_and_clears_the_flag() -> None:
    resource = await make_started()
    await resource.shutdown()
    late = resource.task_bucket.spawn(asyncio.sleep(3600), name="late")

    await resource.initialize()
    await asyncio.wait([late], timeout=1)

    assert late.cancelled()
    assert resource.task_bucket.shutdown_stage_finished is False
    await resource.shutdown()


class SpawnsIntoParentOnShutdown(ConcreteResource):
    """A child whose shutdown hook starts a task in its parent's bucket, after the parent's stage finished."""

    late: list[asyncio.Task[None]]

    async def on_shutdown(self) -> None:
        assert self.parent is not None
        self.late.append(self.parent.task_bucket.spawn(asyncio.sleep(3600), name="late-from-child"))


async def test_tasks_left_in_the_bucket_are_cancelled_once_the_children_stop(caplog: pytest.LogCaptureFixture) -> None:
    """A task a child starts in its parent's finished bucket is cancelled when the parent finishes stopping.

    Apps are recreated rather than restarted, so for an app nothing else would ever cancel it.
    """
    parent = ConcreteResource(hassette=make_mock_hassette(sealed=False))
    child = parent.add_child(SpawnsIntoParentOnShutdown)
    child.late = []
    await parent.initialize()

    with caplog.at_level(logging.WARNING):
        await parent.shutdown()
    [late] = child.late
    await asyncio.wait([late], timeout=1)

    assert LATE_ARRIVAL_MESSAGE in caplog.text
    assert late.cancelled()
