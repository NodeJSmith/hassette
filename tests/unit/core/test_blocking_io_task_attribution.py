"""Blocking calls and freezes are credited to the app whose task made them, whatever else ran meanwhile.

Each test runs through a real ``CommandExecutor``'s bind and unbind. Tier 2 cases block for zero seconds, since
interception sees the call itself; Tier 1 cases hold the loop long enough for the watchdog thread to notice.
"""

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from hassette.core.block_io_guard import MonkeypatchEvent, install, uninstall
from hassette.core.command_executor import CommandExecutor
from hassette.core.execution_context import ExecutionContext
from hassette.core.hook_runs import running_hooks
from hassette.core.loop_watchdog import LoopWatchdog, WatchdogEvent

from .conftest import make_blocking_io_hassette, make_executor

pytestmark = [
    pytest.mark.usefixtures("patch_command_executor_repository"),
    pytest.mark.filterwarnings("ignore::hassette.exceptions.HassetteBlockingIOWarning"),
    pytest.mark.asyncio(loop_scope="function"),
]

FREEZE_SECONDS = 0.4
"""Longer than the watchdog's lag threshold plus several polls."""


def blocking_call() -> None:
    """A call Tier 2 intercepts, held for no time."""
    time.sleep(0)


@contextmanager
def running_as(executor: CommandExecutor, app_key: str) -> Iterator[str]:
    """Bind an execution of ``app_key`` for the block, as ``execute_handler`` does; yields its execution ID."""
    execution_id, tokens = executor.bind_execution_context(ExecutionContext(app_key=app_key, instance_name=None))
    try:
        yield execution_id
    finally:
        executor.unbind_execution_context(tokens)


async def run_past_another_execution(executor: CommandExecutor, block: Callable[[], None]) -> str:
    """Run ``block`` in app_a's execution after app_b's has started and ended during app_a's await."""
    a_bound, b_done = asyncio.Event(), asyncio.Event()

    async def handler_a() -> str:
        with running_as(executor, "app_a") as execution_id:
            a_bound.set()
            await b_done.wait()
            block()
            return execution_id

    async def handler_b() -> None:
        await a_bound.wait()
        with running_as(executor, "app_b"):
            await asyncio.sleep(0)
        b_done.set()

    execution_id, _ = await asyncio.gather(handler_a(), handler_b())
    return execution_id


@pytest.fixture
async def intercepted() -> AsyncIterator[tuple[CommandExecutor, list[MonkeypatchEvent]]]:
    """An executor with Tier 2 installed on this loop's thread, and the events it records."""
    events: list[MonkeypatchEvent] = []
    executor = make_executor()
    with patch.object(executor, "record_blocking_event", side_effect=events.append):
        assert install(make_blocking_io_hassette(), loop_thread_id=threading.get_ident(), executor=executor)
        try:
            yield executor, events
        finally:
            uninstall()


class TestInterceptedCalls:
    async def test_call_after_another_execution_ended_is_credited_to_its_own_app(
        self, intercepted: tuple[CommandExecutor, list[MonkeypatchEvent]]
    ) -> None:
        executor, events = intercepted

        execution_id = await run_past_another_execution(executor, blocking_call)

        [event] = events
        assert (event.app_key, event.execution_id, event.reason) == ("app_a", execution_id, "attributed")

    async def test_call_in_a_task_the_handler_started_is_credited_to_the_app(
        self, intercepted: tuple[CommandExecutor, list[MonkeypatchEvent]]
    ) -> None:
        """The task keeps its app even when it outlives the handler that started it."""
        executor, events = intercepted
        handler_ended = asyncio.Event()

        async def background() -> None:
            await handler_ended.wait()
            blocking_call()

        with running_as(executor, "app_a"):
            task = asyncio.create_task(background())
        handler_ended.set()
        await task

        [event] = events
        assert (event.app_key, event.reason) == ("app_a", "attributed")

    async def test_framework_call_during_an_app_execution_is_not_credited_to_the_app(
        self, intercepted: tuple[CommandExecutor, list[MonkeypatchEvent]]
    ) -> None:
        executor, events = intercepted
        app_bound, call_made = asyncio.Event(), asyncio.Event()

        async def handler() -> None:
            with running_as(executor, "app_a"):
                app_bound.set()
                await call_made.wait()

        async def framework_work() -> None:
            await app_bound.wait()
            blocking_call()
            call_made.set()

        await asyncio.gather(handler(), framework_work())

        [event] = events
        assert (event.app_key, event.execution_id, event.reason) == (None, None, "framework")

    async def test_calls_in_lifecycle_hooks_are_credited_to_the_app_whose_hooks_they_are(
        self, intercepted: tuple[CommandExecutor, list[MonkeypatchEvent]]
    ) -> None:
        """Even when another app's handler asked for the reload, and for a task the hook leaves running."""
        executor, events = intercepted

        async def left_running() -> None:
            blocking_call()

        with running_as(executor, "caller"):
            with running_hooks("reloaded", "reloaded.0"):
                blocking_call()
                task = asyncio.create_task(left_running())
            await task
            blocking_call()

        assert [(event.app_key, event.execution_id is None) for event in events] == [
            ("reloaded", True),
            ("reloaded", True),
            ("caller", False),
        ]


async def freeze_events(
    executor: CommandExecutor, run: Callable[[], Awaitable[object]]
) -> tuple[object, list[WatchdogEvent]]:
    """Await ``run()`` under a fast watchdog; return its result and the stalls reported once the loop recovered."""
    events: list[WatchdogEvent] = []
    reported = asyncio.Event()
    loop = asyncio.get_running_loop()

    def on_stall(event: WatchdogEvent) -> None:
        events.append(event)
        loop.call_soon_threadsafe(reported.set)

    with patch("hassette.core.loop_watchdog.WATCHDOG_INTERVAL_SECONDS", 0.06):
        watchdog = LoopWatchdog(
            make_blocking_io_hassette(lag_threshold_seconds=0.15),
            loop=loop,
            loop_thread_id=threading.get_ident(),
            executor=executor,
            on_stall=on_stall,
        )
    watchdog.start()
    try:
        result = await run()
        async with asyncio.timeout(5):
            await reported.wait()
    finally:
        watchdog.stop()
    return result, events


class TestFreezes:
    async def test_freeze_after_another_execution_ended_is_credited_to_its_own_app(self) -> None:
        executor = make_executor()

        execution_id, events = await freeze_events(
            executor, lambda: run_past_another_execution(executor, lambda: time.sleep(FREEZE_SECONDS))
        )

        assert (events[0].app_key, events[0].execution_id, events[0].reason) == ("app_a", execution_id, "attributed")

    async def test_framework_freeze_during_an_app_execution_is_not_credited_to_the_app(self) -> None:
        executor = make_executor()

        async def freeze_beside_a_waiting_handler() -> None:
            app_bound, froze = asyncio.Event(), asyncio.Event()

            async def handler() -> None:
                with running_as(executor, "app_a"):
                    app_bound.set()
                    await froze.wait()

            async def framework_work() -> None:
                await app_bound.wait()
                time.sleep(FREEZE_SECONDS)  # noqa: ASYNC251 - the freeze under test
                froze.set()

            await asyncio.gather(handler(), framework_work())

        _, events = await freeze_events(executor, freeze_beside_a_waiting_handler)

        assert (events[0].app_key, events[0].execution_id, events[0].reason) == (None, None, "displaced")
