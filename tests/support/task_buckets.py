"""Test helpers for TaskBucket arrangements Hassette sets up at runtime."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock, Mock

from hassette.core.sync_executor import SyncExecutor
from hassette.task_bucket import TaskBucket, make_task_factory
from tests.support.mock_hassette import make_mock_hassette

LATE_ARRIVAL_MESSAGE = "arrived after its owner stopped"
"""Text of ``TaskBucket.add()``'s WARNING for a task that lands in a bucket whose owner has stopped.

Both outcomes share it: a task whose own context chose the bucket is cancelled, a root-fallback one keeps running.
"""


@dataclass(frozen=True)
class LoopHooks:
    """A loop's task factory and exception handler, which a running Hassette replaces as a pair.

    Capture before Hassette starts and restore in teardown, so a later test on the shared session loop never
    routes tasks to, or reports failures through, a stopped instance.
    """

    task_factory: Any
    exception_handler: Any

    @classmethod
    def capture(cls, loop: asyncio.AbstractEventLoop) -> "LoopHooks":
        return cls(loop.get_task_factory(), loop.get_exception_handler())

    def restore(self, loop: asyncio.AbstractEventLoop) -> None:
        loop.set_task_factory(self.task_factory)
        loop.set_exception_handler(self.exception_handler)


@contextmanager
def stopped_fallback_task_factory(bucket: TaskBucket | None = None) -> Iterator[TaskBucket]:
    """Install a TaskBucket as the running loop's task-factory fallback for the wrapped block.

    The arrangement ``Hassette`` has during exit: its TaskBucket is the loop's fallback bucket (see
    ``make_task_factory``) and its task-cancel stage has finished, so a task created through the loop with no
    bucket in context lands there with a late-arrival WARNING and keeps running (a root-fallback arrival is not
    cancelled; one whose own context names the bucket is). With no ``bucket``, a fresh one is created with
    its stage already finished; pass a resource's own bucket to have that resource's shutdown finish it.
    Yields the bucket, so a test can check what arrived late.
    """
    if bucket is None:
        bucket = TaskBucket(make_mock_hassette(), sync_executor=Mock(spec=SyncExecutor))
        bucket.mark_shutdown_stage_finished()
    loop = asyncio.get_running_loop()
    previous_factory = loop.get_task_factory()
    loop.set_task_factory(make_task_factory(bucket))  # pyright: ignore[reportArgumentType]
    try:
        yield bucket
    finally:
        loop.set_task_factory(previous_factory)


def make_closing_task_bucket() -> MagicMock:
    """Build a task_bucket stub whose ``spawn()`` closes coroutines instead of running them.

    Every coroutine handed to ``spawn()`` is closed immediately so it is never reported as
    "never awaited", and the returned task mock reports ``done() is True``.

    Nothing is ever scheduled on the event loop, so reach for this when a test asserts on what
    was spawned rather than on its effects. Contrast ``tests.support.helpers.make_task_bucket``,
    which spawns real tasks.

    Timing caveat: ``add_done_callback`` invokes its callback synchronously, where a real
    completed future defers it through ``loop.call_soon``. A caller that decrements bookkeeping
    from that callback (e.g. ``BusService``'s dispatch-pending counter) still ends up balanced,
    but the ordering relative to surrounding awaits differs.
    """
    bucket = MagicMock()
    bucket.shutdown_stage_finished = False
    task = MagicMock()
    task.done.return_value = True
    task.add_done_callback.side_effect = lambda callback: callback(task)

    def _spawn(coro: object, **kwargs: object) -> MagicMock:  # noqa: ARG001
        if asyncio.iscoroutine(coro):
            coro.close()
        return task

    bucket.spawn.side_effect = _spawn
    return bucket
