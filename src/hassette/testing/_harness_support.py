"""Timeouts, wait helpers, and teardown helpers used by the test harness."""

import asyncio
import contextlib
import typing
from collections.abc import Callable, Generator, Iterable
from typing import TYPE_CHECKING, Any

from hassette.schemas.app_config_shape import normalize_app_config
from hassette.testing.config import WAIT_FOR_READY_TIMEOUT_SECONDS
from hassette.utils.func_utils import is_async_callable

if TYPE_CHECKING:
    from hassette.app.app import App
    from hassette.config import HassetteConfig
    from hassette.config.classes import AppManifest
    from hassette.testing._harness import HassetteHarness


# Do not use raw floats in harness code — reference these constants instead so
# any future re-tuning is a single-site edit.
class Timeouts:
    """Centralised timeout constants for the test harness.

    All values are in seconds. Rationale for each value is documented below.
    Changing a value here propagates everywhere the constant is used.
    """

    # How long HassetteHarness.start() waits for all children to become ready.
    # 5 s gives enough headroom for slow CI machines without masking real hangs.
    # Patching this doesn't change the app under test's startup limit, which start_harness() sets in the config.
    # Shared with hassette.testing._reset via WAIT_FOR_READY_TIMEOUT_SECONDS in
    # hassette.testing.config (that module, not this one, is the single source of truth —
    # see the comment there for why).
    WAIT_FOR_READY: float = WAIT_FOR_READY_TIMEOUT_SECONDS

    # How long seed_states() waits for sent events to reach the state cache and for the cache's write lock.
    # Under test conditions neither takes long; 5 s is a generous upper bound that catches genuine deadlocks
    # without false-positive failures on slow machines.
    STATE_SEED: float = 5.0


def first_pass_timeout(config: "HassetteConfig", manifests: "Iterable[AppManifest]") -> float:
    """How long the pass that starts the apps may take: apps start at once, and one app's instances in turn."""
    most_instances = max((len(normalize_app_config(manifest.app_config)) for manifest in manifests), default=0)
    return Timeouts.WAIT_FOR_READY + most_instances * config.lifecycle.app_startup_timeout_seconds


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


def pending_app_tasks(harness: "HassetteHarness", app: "App") -> "list[asyncio.Task[Any]]":
    """The app's pending tasks: those in ``app.task_bucket``, and the running work in its ``Bus``'s bucket."""
    return [*app.task_bucket.pending_tasks(), *harness.bus_service.running_work(app.bus)]


async def wait_handlers_idle(harness: "HassetteHarness", deadline: float) -> bool:
    """Wait until every sent event's handlers, and the error handlers of failed callbacks, have finished.

    Returns:
        False if any is still running at ``deadline``. When it returns True, nothing has yielded since the check.
    """
    bus_service = harness.bus_service
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        try:
            await bus_service.await_dispatch_idle(timeout=remaining)
        except TimeoutError:
            return False
        if not await wait_tasks(harness.mock_executor.pending_error_handlers(), deadline):
            return False
        # Re-checked together: an error handler can send an event whose handler fails in turn.
        if bus_service.is_dispatch_idle and not harness.mock_executor.pending_error_handlers():
            return True


def describe_handler_work(harness: "HassetteHarness") -> str:
    """Describe what ``wait_handlers_idle`` is waiting on, for timeout messages."""
    bus_service = harness.bus_service
    error_handler_names = [t.get_name() for t in harness.mock_executor.pending_error_handlers()]
    return (
        f"events in transit: {bus_service.dispatch_inbound_count}, "
        f"handler tasks running: {bus_service.dispatch_pending_count}, "
        f"error handlers running: {error_handler_names}"
    )
