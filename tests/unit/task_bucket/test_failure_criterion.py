"""Which bucket task failures are reported, to whom, and what a stopped bucket does with late work (spec 170 D4, D10).

Each test installs ``make_task_factory`` and ``make_exception_handler`` on the running loop, as ``Hassette`` and
the test harness do, with a ``make_mock_hassette()`` whose ``failure_sink`` collects the reported failures.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest

from hassette import context as ctx
from hassette.core.sync_executor import SyncExecutor
from hassette.task_bucket import TaskBucket, make_exception_handler, make_task_factory
from hassette.testing._harness import collect_unretrieved_task_failures
from tests.support.mock_hassette import make_mock_hassette
from tests.support.task_buckets import LATE_ARRIVAL_MESSAGE
from tests.unit.resources.conftest import ConcreteResource

if TYPE_CHECKING:
    from hassette.resources.base import Resource


class Installed:
    """The loop's root bucket, an owned child bucket, and the failures reported through the sink."""

    def __init__(self) -> None:
        self.hassette = make_mock_hassette(sealed=False)
        # Hassette is itself the owner of a task created with no bucket in context; report_failure logs on it.
        self.hassette.lifecycle_logger = logging.getLogger("hassette.test_failure_criterion")
        self.hassette.unique_name = "Hassette"
        self.failures: list[tuple[Resource, BaseException]] = []
        self.hassette.failure_sink = lambda owner, exc: self.failures.append((owner, exc))
        self.root = TaskBucket(self.hassette, sync_executor=Mock(spec=SyncExecutor))
        self.owner = ConcreteResource(hassette=self.hassette)
        self.owned = self.owner.task_bucket
        self.previous_calls: list[dict[str, Any]] = []


@pytest.fixture
async def installed() -> AsyncIterator[Installed]:
    loop = asyncio.get_running_loop()
    state = Installed()
    previous_factory = loop.get_task_factory()
    previous_handler = loop.get_exception_handler()

    def previous(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        state.previous_calls.append(context)

    loop.set_task_factory(make_task_factory(state.root))  # pyright: ignore[reportArgumentType]
    loop.set_exception_handler(make_exception_handler(state.root, previous))
    try:
        yield state
    finally:
        loop.set_task_factory(previous_factory)
        loop.set_exception_handler(previous_handler)


async def fail(message: str) -> None:
    await asyncio.sleep(0)
    raise RuntimeError(message)


async def test_unretrieved_failure_is_reported_with_the_owning_buckets_owner(installed: Installed) -> None:
    task = installed.owned.spawn(fail("nobody awaited me"), name="orphan")
    await asyncio.wait([task])
    del task  # drop the last reference so the task is collected, which is when its failure is reported

    await collect_unretrieved_task_failures()

    [(owner, exc)] = installed.failures
    assert owner is installed.owner
    assert str(exc) == "nobody awaited me"


async def test_task_created_with_no_bucket_in_context_is_owned_by_hassette(installed: Installed) -> None:
    task = asyncio.create_task(fail("rootless"))
    await asyncio.wait([task])
    del task

    await collect_unretrieved_task_failures()

    [(owner, exc)] = installed.failures
    assert owner is installed.hassette
    assert str(exc) == "rootless"


async def test_inherited_task_belongs_to_the_bucket_current_where_it_was_created(installed: Installed) -> None:
    with ctx.use_task_bucket(installed.owned):
        task = asyncio.create_task(fail("inherited"))
    await asyncio.wait([task])
    del task

    await collect_unretrieved_task_failures()

    assert [owner for owner, _ in installed.failures] == [installed.owner]


async def test_gather_with_return_exceptions_retrieves_the_failure(installed: Installed) -> None:
    results = await asyncio.gather(installed.owned.spawn(fail("handled")), return_exceptions=True)

    await collect_unretrieved_task_failures()

    assert isinstance(results[0], RuntimeError)
    assert installed.failures == []


async def test_awaited_and_caught_failure_is_not_reported(installed: Installed) -> None:
    with pytest.raises(RuntimeError, match="caught"):
        await installed.owned.spawn(fail("caught"))

    await collect_unretrieved_task_failures()

    assert installed.failures == []


async def test_contexts_that_are_not_task_failures_go_to_the_replaced_handler(installed: Installed) -> None:
    loop = asyncio.get_running_loop()
    context = {"message": "something else went wrong"}

    loop.call_exception_handler(context)

    assert installed.previous_calls == [context]
    assert installed.failures == []


async def test_a_task_arriving_after_the_stage_finished_is_warned_about_and_cancelled_before_it_runs(
    installed: Installed, caplog: pytest.LogCaptureFixture
) -> None:
    bucket = installed.owned
    bucket.mark_shutdown_stage_finished()

    ran: list[str] = []

    async def late_body() -> None:
        ran.append("late")

    with caplog.at_level(logging.WARNING):
        late = bucket.spawn(late_body(), name="late")
    await asyncio.wait([late])

    assert late.cancelled()
    assert ran == []
    assert [r.getMessage() for r in caplog.records if LATE_ARRIVAL_MESSAGE in r.getMessage()] != []


async def test_no_warning_before_the_stage_finishes(installed: Installed, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        task = installed.owned.spawn(asyncio.sleep(0), name="on time")
        await task

    assert LATE_ARRIVAL_MESSAGE not in caplog.text


async def test_reset_for_restart_clears_the_flag_so_new_tasks_run(installed: Installed) -> None:
    bucket = installed.owned
    bucket.mark_shutdown_stage_finished()

    bucket.reset_for_restart()
    task = bucket.spawn(asyncio.sleep(0, "ran"), name="after-restart")

    assert bucket.shutdown_stage_finished is False
    assert await task == "ran"


async def test_reset_for_restart_leaves_a_running_bucket_alone(installed: Installed) -> None:
    bucket = installed.owned
    running = bucket.spawn(asyncio.sleep(10), name="running")

    bucket.reset_for_restart()
    await asyncio.sleep(0)

    assert not running.done()
    running.cancel()
