"""Show what a timed-out test was doing when it ran in an xdist worker.

pytest-timeout's thread method writes its report to the terminal and then exits the process. In a worker that
output is lost: xdist discards a worker's stdout. This plugin replaces the timer in workers with one that writes
to stderr, which workers share with the controller, so the report reaches the CI log.

It also prints the chain of awaits in each asyncio task. When a test is stuck on an ``await``, the main thread
is only waiting in the event loop, so the thread stacks alone don't show which one.

Registered in ``tests/conftest.py``'s ``pytest_plugins``. Runs without xdist keep pytest-timeout's own report.
"""

import asyncio
import faulthandler
import gc
import inspect
import os
import sys
import threading
import traceback
from collections.abc import Iterator
from types import FrameType

import pytest
import pytest_timeout
from _pytest.capture import CaptureManager

REPORT_LIMIT_SECONDS = 30
ASYNC_GENERATOR_STEPS = ("async_generator_asend", "async_generator_athrow")
"""Types ``async for`` and ``async with`` await on an async generator. CPython exposes neither by name."""


def pytest_timeout_set_timer(item: pytest.Item, settings: pytest_timeout.Settings) -> bool | None:
    """Start this plugin's timer in an xdist worker; return None elsewhere so pytest-timeout starts its own."""
    if not hasattr(item.config, "workerinput") or settings.method != "thread":
        return None

    timer = threading.Timer(settings.timeout, report_and_exit, (item, settings))
    timer.name = f"{__name__} {item.nodeid}"

    def cancel() -> None:
        timer.cancel()
        timer.join()

    # pytest-timeout's own cancel hook calls this attribute.
    item.cancel_timeout = cancel  # pyright: ignore[reportAttributeAccessIssue]
    timer.start()
    return True


def report_and_exit(item: pytest.Item, settings: pytest_timeout.Settings) -> None:
    """Write the test's id, captured output, thread stacks and task awaits to stderr, then end the worker."""
    if not settings.disable_debugger_detection and pytest_timeout.is_debugging():
        return
    try:
        # Exits even if writing the report blocks.
        faulthandler.dump_traceback_later(REPORT_LIMIT_SECONDS, exit=True, file=sys.__stderr__ or sys.stderr)
        # Capture redirects stderr to a file; suspending it points stderr back at the CI log.
        capture = item.config.pluginmanager.getplugin("capturemanager")
        captured = ""
        if isinstance(capture, CaptureManager):
            capture.suspend(in_=False)
            captured = "".join(capture.read_global_capture()) + read_capture_fixtures(item)
        sys.stderr.write(f"\n+++ Timeout: {item.nodeid} ran longer than {settings.timeout:g}s +++\n{captured}\n")
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        # Last, because it runs the reprs of whatever the tasks hold, which can raise or block.
        write_task_awaits()
    except Exception:
        traceback.print_exc()
    finally:
        sys.stderr.flush()
        os._exit(1)


def read_capture_fixtures(item: pytest.Item) -> str:
    """Return what a ``capsys``-style fixture the test uses is holding, which the global capture doesn't have."""
    fixtures = getattr(item, "funcargs", {}).values()
    parts = [
        part for fixture in fixtures if isinstance(fixture, pytest.CaptureFixture) for part in fixture.readouterr()
    ]
    return "".join(part.decode(errors="replace") if isinstance(part, bytes) else part for part in parts)


def write_task_awaits() -> None:
    """Write each unfinished task and the chain of awaits it is stuck in, outermost first, to stderr."""
    # This runs on the timer's thread, which has no reference to the loops the test uses. type() rather than
    # isinstance(), which raises on a weakref proxy whose target is gone.
    objects = gc.get_objects()
    loops = [obj for obj in objects if issubclass(type(obj), asyncio.AbstractEventLoop) and obj.is_running()]
    for loop in loops:
        for task in asyncio.all_tasks(loop):
            sys.stderr.write(f"\nTask {task!r}:\n")
            stack = traceback.StackSummary.extract((frame, frame.f_lineno) for frame in await_chain(task.get_coro()))
            sys.stderr.writelines(stack.format())


def await_chain(awaited: object) -> Iterator[FrameType]:
    """Yield the frame of a suspended coroutine, then of each coroutine or generator it awaits, outermost first."""
    while awaited is not None:
        if type(awaited).__name__ in ASYNC_GENERATOR_STEPS:
            # A step has no attribute for its generator, only a reference the garbage collector can see.
            awaited = next((ref for ref in gc.get_referents(awaited) if inspect.isasyncgen(ref)), None)
            continue
        # The attribute names differ for coroutines, generators and async generators.
        frame = getattr(awaited, "cr_frame", None) or getattr(awaited, "gi_frame", None)
        frame = frame or getattr(awaited, "ag_frame", None)
        if frame is not None:
            yield frame
        inner = getattr(awaited, "cr_await", None) or getattr(awaited, "gi_yieldfrom", None)
        awaited = inner or getattr(awaited, "ag_await", None)
