"""Timeouts, wait helpers, and teardown/dispatch helpers used by the test harness."""

import asyncio
import contextlib
import inspect
import traceback
import typing
from collections.abc import Awaitable, Callable, Generator
from logging import getLogger
from typing import Any

from hassette.testing.config import WAIT_FOR_READY_TIMEOUT_SECONDS
from hassette.testing.exceptions import HandlerError
from hassette.types.enums import FailureKind
from hassette.utils.func_utils import is_async_callable

if typing.TYPE_CHECKING:
    from hassette.resources.base import Resource
    from hassette.testing._harness_resources import FailureReport, RecordingHassette

LOGGER = getLogger(__name__)


# Do not use raw floats in harness code — reference these constants instead so
# any future re-tuning is a single-site edit.
class Timeouts:
    """Centralised timeout constants for the test harness.

    All values are in seconds. Rationale for each value is documented below.
    Changing a value here propagates everywhere the constant is used.
    """

    # How long HassetteHarness.start() waits for all children to become ready.
    # 5 s gives enough headroom for slow CI machines without masking real hangs.
    # Shared with hassette.testing._reset via WAIT_FOR_READY_TIMEOUT_SECONDS in
    # hassette.testing.config (that module, not this one, is the single source of truth —
    # see the comment there for why).
    WAIT_FOR_READY: float = WAIT_FOR_READY_TIMEOUT_SECONDS

    # How long seed_state() waits to acquire the StateProxy write lock.
    # Under test conditions the lock should never be contended for long; 5 s is
    # a generous upper bound that catches genuine deadlocks without false-positive
    # failures on slow machines.
    STATE_SEED_LOCK: float = 5.0


async def wait_for(
    predicate: Callable[[], bool] | Callable[[], typing.Awaitable[bool]],
    *,
    timeout: float = 3.0,
    interval: float = 0.02,
    desc: str = "condition",
) -> None:
    """Poll ``predicate`` until it returns a truthy value or ``timeout`` elapses.

    Args:
        predicate: A zero-argument callable returning a bool. May be sync or async;
            an async predicate is awaited on each poll.
        timeout: Maximum seconds to keep polling before giving up.
        interval: Seconds to sleep between polls.
        desc: Description of the awaited condition, included in the timeout message.

    Raises:
        TimeoutError: The predicate stayed falsy for ``timeout`` seconds. This is the
            stdlib ``TimeoutError``, not the ``DrainTimeout`` the drain helpers raise.
    """
    is_async = is_async_callable(predicate)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        result = (await predicate()) if is_async else predicate()  # pyright: ignore[reportGeneralTypeIssues]
        if result:
            return
        if loop.time() >= deadline:
            raise TimeoutError(f"Timed out waiting for {desc}")
        await asyncio.sleep(interval)


@contextlib.contextmanager
def collect_shutdown_errors(
    errors: list[Exception],
    exc_types: type[Exception] | tuple[type[Exception], ...] = Exception,
) -> Generator[None, None, None]:
    """Run the wrapped block, appending any matching exception to ``errors`` instead of raising.

    Used by ``HassetteHarness.stop()`` so a failure in one teardown step doesn't skip the rest —
    all collected errors are raised together as an ExceptionGroup once teardown finishes.
    """
    try:
        yield
    except exc_types as exc:
        errors.append(exc)


async def harness_dispatch(
    invoke_fn: Callable[[], Awaitable[None]],
    error_handler: Callable[..., Any] | None,
    make_error_context: Callable[[Exception], Any],
    *,
    hassette: "RecordingHassette",
    source: "Resource",
    label: str,
) -> None:
    """Run one handler or job the way the harness's stub executors do, reporting a failure instead of raising.

    Like production's ``CommandExecutor``, a failure is logged at ERROR and never propagates. It is reported to
    ``hassette`` as a ``RUNTIME`` failure from ``source``, then the error handler (when there is one) runs inline
    so the drain covers it. A registered error handler doesn't turn the failure into a success.

    The harness does NOT test timeout enforcement, task spawn isolation, or failure counters; those are covered by
    integration tests via the real CommandExecutor.
    """
    try:
        await invoke_fn()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        LOGGER.error("Harness dispatch failed (%s)", label, exc_info=exc)
        hassette.report_failure(source, exc, FailureKind.RUNTIME, label=label)
        if error_handler is not None:
            await run_error_handler(error_handler, make_error_context(exc), hassette=hassette, source=source)


async def run_error_handler(
    error_handler: Callable[..., Any], ctx: Any, *, hassette: "RecordingHassette", source: "Resource"
) -> None:
    """Run a user error handler inline, reporting its failure as a ``RUNTIME`` failure from ``source``."""
    try:
        result = error_handler(ctx)
        if inspect.isawaitable(result):
            await result
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        label = f"error handler: {getattr(error_handler, '__qualname__', repr(error_handler))}"
        LOGGER.error("Error handler raised during harness dispatch (%s)", label, exc_info=exc)
        hassette.report_failure(source, exc, FailureKind.RUNTIME, label=label)


def format_failure_note(label: str, exc: BaseException) -> str:
    """A note carrying another failure's full traceback, prefixed with what failed."""
    return f"{label}:\n{''.join(traceback.format_exception(exc)).rstrip()}"


def failure_from_reports(reports: "list[FailureReport]") -> BaseException | None:
    """The exception that surfaces ``RUNTIME`` reports, or None when there are none.

    Adds a note naming what failed (its report label) to each original exception, in place, so pass each report
    once; ``take_failures()`` removes the reports it returns, which guarantees that. ``Exception``s are grouped into a
    ``HandlerError``. A non-``Exception`` (``pytest.fail()``, ``pytest.skip()`` in a handler) can't join a group, so the
    first one is returned as is, with every other failure attached as a note.
    """
    if not reports:
        return None
    for report in reports:
        report.exc.add_note(report.label)
    first_base = next((r for r in reports if not isinstance(r.exc, Exception)), None)
    if first_base is not None:
        for report in reports:
            if report is not first_base:
                first_base.exc.add_note(format_failure_note(f"also failed: {report.label}", report.exc))
        return first_base.exc
    count = len(reports)
    excs = [r.exc for r in reports if isinstance(r.exc, Exception)]
    return HandlerError(f"{count} failure{'s' if count != 1 else ''} in the app under test", excs)
