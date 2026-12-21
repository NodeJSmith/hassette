"""Timeouts, wait helpers, and teardown/dispatch helpers used by the test harness."""

import asyncio
import contextlib
import inspect
import typing
from collections.abc import Awaitable, Callable, Generator
from typing import Any, Protocol

from hassette.testing.config import WAIT_FOR_READY_TIMEOUT_SECONDS
from hassette.utils.func_utils import is_async_callable


class ReportFailureFn(Protocol):
    """``Hassette.report_failure`` with the owner already bound."""

    def __call__(self, exc: BaseException, *, note: str | None = None) -> None: ...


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


def add_note(exc: BaseException, note: str) -> None:
    """``exc.add_note(note)``, skipped for an exception that can't take one (frozen or slotted)."""
    with contextlib.suppress(Exception):
        exc.add_note(note)


async def harness_dispatch(
    invoke_fn: Callable[[], Awaitable[None]],
    error_handler: Callable[..., Any] | None,
    make_error_context: Callable[[Exception], Any],
    report: ReportFailureFn,
) -> None:
    """Shared dispatch logic for bus and scheduler harness stubs.

    Absorbs a handler failure the way production's ``CommandExecutor`` does: ``report`` it (the stubs bind
    ``Hassette.report_failure`` with the handler's owner), then run the error handler inline, reporting its
    own failure too. The harness does NOT test timeout enforcement, task spawn isolation, or the failure
    counter; integration tests cover those via the real CommandExecutor.

    Every ``BaseException`` except cancellation, ``KeyboardInterrupt`` and ``SystemExit`` is reported, so
    ``pytest.fail()`` inside a handler fails the test at harness exit. The error handler runs only for an
    ``Exception``, as in production.
    """
    try:
        await invoke_fn()
    except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        # Reported, not raised: the harness raises it when the block exits. Raising it at the simulate_* call
        # instead is #1329.
        report(exc)
        if error_handler is None or not isinstance(exc, Exception):
            return
        ctx = make_error_context(exc)
        try:
            result = error_handler(ctx)
            if inspect.isawaitable(result):
                await result
        except Exception as handler_exc:
            report(handler_exc, note="raised by an error handler")


async def wait_tasks(tasks: "list[asyncio.Task[Any]]", deadline: float) -> bool:
    """Wait for ``tasks`` until ``deadline``; return False if any is still pending.

    Its own frame holds the task list, so it is gone before the caller raises ``DrainTimeout``: a
    traceback that kept it alive would hold a failed task's last reference past the harness's exit read,
    and its failure would go unreported. It does not retrieve exceptions.
    """
    if not tasks:
        return True
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        return False
    _done, still_pending = await asyncio.wait(tasks, timeout=remaining)
    return not still_pending
