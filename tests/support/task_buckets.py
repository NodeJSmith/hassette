"""Test helpers for TaskBucket arrangements Hassette sets up at runtime."""

import asyncio
from unittest.mock import MagicMock

LATE_ARRIVAL_MESSAGE = "arrived after its owner stopped"
"""Text of ``TaskBucket.add()``'s WARNING for a task that lands in a bucket whose owner has stopped.

The task is also cancelled before it runs.
"""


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
