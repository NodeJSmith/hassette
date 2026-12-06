"""Module-level structural-operation functions for Hassette resources.

Structural operations are module-level functions taking the resource as first argument, so they
stay off App's public surface: they are invoked as ``start_children_and_wait(resource)`` instead
of ``resource.start_children_and_wait()``.
"""

import asyncio
import typing

from hassette_wire import ResourceStatus

from hassette.context import use_task_bucket
from hassette.exceptions import ResourceFailedError
from hassette.resources.lifecycle import create_lifecycle_task, handle_failed, start
from hassette.resources.shutdown_deadline import format_bound, shutdown_hook_bound, tighten_shutdown_deadline
from hassette.resources.shutdown_outcome import ShutdownOutcome, ShutdownResult, incomplete_outcome, merge_outcomes
from hassette.utils.exception_utils import failure_type_name
from hassette.utils.service_utils import (
    WaveOutcome,
    describe_children,
    describe_error,
    describe_wave_causes,
    wait_for_wave,
)

if typing.TYPE_CHECKING:
    from hassette.resources.base import Resource
    from hassette.utils.service_utils import WaveResult


# NOTE: `Resource` is imported only under TYPE_CHECKING above. `hassette.resources.base` imports
# `run_hooks` and `ordered_children_for_shutdown` from this module at module level, so a top-level
# `from hassette.resources.base import Resource` here would be a genuine circular import. Every
# function below only touches `Resource` for type annotations (duck-typed at runtime).


async def start_children_and_wait(resource: "Resource", timeout: float | None = None) -> None:
    """Start all children concurrently and block until each has initialized and is ready.

    All children are started simultaneously — ``depends_on`` ordering is
    not enforced. Use ``Hassette.run_forever()`` for wave-based startup.
    Like a startup wave there, the wait joins each child's initialization
    attempt, so a failed child fails the wait at once.

    Args:
        resource: The resource whose children should be started.
        timeout: Seconds to wait for initialization and readiness. ``None`` uses
            ``config.startup_timeout_seconds``.

    Raises:
        ResourceFailedError: If a child's initialization fails. It names the
            first failed child (``resource_name``, ``original``), is chained from
            that child's exception, and its message names any other failed
            children. Each child already reported its own failure.
        RuntimeError: If every failed child's attempt was cancelled rather than
            raising.
        TimeoutError: If any child is not ready within the timeout or
            if shutdown is requested during the wait.
    """
    if not resource.children:
        return

    attempts = {child: start(child) for child in resource.children}

    effective_timeout = timeout if timeout is not None else resource.hassette.config.lifecycle.startup_timeout_seconds
    result = await wait_for_wave(attempts, timeout=effective_timeout, shutdown_event=resource.hassette.shutdown_event)
    if result.outcome is WaveOutcome.OK:
        return
    child_statuses = describe_children(resource)
    if result.outcome is WaveOutcome.FAILED:
        raise children_failed_error(resource, result)
    if result.outcome is WaveOutcome.SHUTDOWN:
        reason = f"shutdown during wait after {effective_timeout}s; child statuses: {child_statuses}"
    else:
        reason = f"timed out after {effective_timeout}s; child statuses: {child_statuses}"
    raise TimeoutError(f"Children of {resource.class_name} did not become ready: {reason}")


def children_failed_error(resource: "Resource", result: "WaveResult") -> Exception:
    """The exception ``start_children_and_wait()`` raises for a wave in which children failed.

    A new ``ResourceFailedError`` for the first child that raised one, chained from it, so the child's own
    instance (shared with its other awaiters) is never mutated. Its message adds the other failed children.
    A cancelled attempt's entry in ``result.errors`` is ``None`` and is skipped; when every failure was a
    cancellation, a ``RuntimeError`` naming the children instead.
    """
    first_index = next((i for i, err in enumerate(result.errors) if isinstance(err, ResourceFailedError)), None)
    if first_index is None:
        return RuntimeError(f"Children of {resource.class_name} failed to initialize: {describe_wave_causes(result)}")
    first = typing.cast("ResourceFailedError", result.errors[first_index])
    others = [
        f"{member.class_name} ({describe_error(err)})"
        for i, (member, err) in enumerate(zip(result.resources, result.errors, strict=True))
        if i != first_index
    ]
    detail = f"other failed children: {', '.join(others)}" if others else None
    return ResourceFailedError(first.resource_name, first.operation, first, detail=detail)


async def initialize_children(resource: "Resource") -> None:
    """Initialize each child that isn't already STARTING or RUNNING, in order; the init body's child step.

    Shared by ``Resource._initialize_body()`` and ``Service._initialize_body()``. A failed child raises its own
    already-reported ``ResourceFailedError``, which the init body's catch hands to ``fail_attempt()``.
    """
    for child in resource.children:
        if child.status in (ResourceStatus.STARTING, ResourceStatus.RUNNING):
            continue
        await child.initialize()


class ShutdownHookTimedOutError(TimeoutError):
    """A shutdown hook outlived its bound and was cancelled.

    Raised by ``run_hooks()`` in place of the bare ``TimeoutError`` from its own bound, so a hook that
    timed out is told apart from one that raised ``TimeoutError`` itself.
    """


async def run_hooks(
    resource: "Resource",
    hooks: list[typing.Callable[[], typing.Awaitable[None]]],
    *,
    continue_on_error: bool = False,
    shutdown_bound: bool = False,
) -> "tuple[Exception, ...]":
    """Execute lifecycle hooks with error handling, each under the resource's own TaskBucket.

    Work a hook starts (``create_task``, ``gather`` over coroutines, a library's background task) belongs to
    the resource whose hook it is: it lands in ``resource.task_bucket`` whoever started the resource, so it is
    cancelled at that resource's task-cancel stage, right after its shutdown hooks, and its failures name it.

    Args:
        resource: The resource the hooks belong to.
        hooks: List of async callables to execute in order.
        continue_on_error: If False (initialize), re-raise the first Exception without reporting it or
            changing status: the catch around the init attempt's own steps reports it (``fail_attempt()``).
            If True (shutdown), report each failure, mark the resource FAILED, and continue to the next hook.
        shutdown_bound: If True, run each hook inline under a cancel-and-wait bound of
            ``shutdown_hook_bound(resource)``: the per-hook ``shutdown_timeout_seconds`` clamped to
            what is left of the operation's deadline. A hook that outlives it is cancelled and
            surfaces as ``ShutdownHookTimedOutError``, handled like any other exception below. Only
            meaningful for shutdown hooks; initialize hooks pass False (they run under a separate
            startup timeout).

    Returns:
        An immutable tuple of the exceptions handled while continuing past failed
        hooks (``continue_on_error=True``), in the order they occurred. Always empty
        when ``continue_on_error=False`` — that mode re-raises on the first failure
        instead of collecting it.

    Raises:
        Exception: The first hook failure, when ``continue_on_error=False``.
        asyncio.CancelledError: Always re-raised regardless of ``continue_on_error`` —
            cancellation is never treated as a handled, continuable failure.
    """
    handled: list[Exception] = []
    for method in hooks:
        try:
            with use_task_bucket(resource.task_bucket):
                if shutdown_bound:
                    await run_bounded_hook(resource, method)
                else:
                    await method()
        except asyncio.CancelledError as exc:
            await handle_failed(resource, exc)
            raise
        except Exception as exc:
            if not continue_on_error:
                raise
            # Reported here, not by handle_failed(): a Service runs its last shutdown hooks after its serve
            # wrapper set STOPPED, and handle_failed() leaves a terminal status alone.
            resource.hassette.report_failure(resource, exc)
            await handle_failed(resource, exc)
            handled.append(exc)
    return tuple(handled)


async def run_bounded_hook(resource: "Resource", method: typing.Callable[[], typing.Awaitable[None]]) -> None:
    """Run one shutdown hook inline under ``shutdown_hook_bound(resource)``.

    Raises ``ShutdownHookTimedOutError`` when the bound expires, including when the hook catches the
    cancellation and returns. A hook that swallows the cancellation holds this await until it returns;
    only the operation's owner can walk away from it.
    """
    bound = shutdown_hook_bound(resource)
    name = getattr(method, "__name__", repr(method))
    resource.lifecycle_logger.debug(
        "%s: entering hook %s with %s bound",
        resource.unique_name,
        name,
        format_bound(bound),
    )
    scope = asyncio.timeout(bound)
    timeout_message = f"shutdown hook {name} timed out after {format_bound(bound)}"
    try:
        async with scope:
            await method()
    except TimeoutError as exc:
        if scope.expired():
            raise ShutdownHookTimedOutError(timeout_message) from exc
        raise
    # a hook that caught its cancellation and returned leaves the block without a TimeoutError
    if scope.expired():
        raise ShutdownHookTimedOutError(timeout_message)


def shutdown_hook_outcome(resource_name: str, hook_errors: "tuple[Exception, ...]") -> ShutdownOutcome:
    """The outcome of the shutdown hooks ``run_hooks()`` handled for ``resource_name``.

    A hook cut off by its bound is ``TIMED_OUT``; one that raised is ``FAILED``. When both happened, the
    timed-out hook ranks worse and gives the reason.
    """
    timed_out = [exc for exc in hook_errors if isinstance(exc, ShutdownHookTimedOutError)]
    if timed_out:
        return ShutdownOutcome(ShutdownResult.TIMED_OUT, reason=f"{resource_name}: {timed_out[0]}")
    if hook_errors:
        return ShutdownOutcome(
            ShutdownResult.FAILED,
            reason=f"{resource_name}: a shutdown hook raised {failure_type_name(hook_errors[0])}",
        )
    return ShutdownOutcome()


def ordered_children_for_shutdown(resource: "Resource") -> "list[Resource]":
    """Return children in shutdown order (reverse insertion)."""
    return list(reversed(resource.children))


async def shutdown_batch(batch: "list[Resource]", *, deadline: float | None) -> ShutdownOutcome:
    """Shut down one batch of children concurrently and merge their outcomes.

    Shared by ``Resource._shutdown_children()`` (one batch: all children) and the root's exit stages
    (one batch per dependency wave). Each caller merges across its own batches.

    The batch has no bound of its own: each child gets ``deadline`` (tightening any it already has;
    normally the caller's own shutdown deadline), and only the operation's owner walks away when that
    deadline passes.

    - A child whose ``shutdown()`` call itself raises makes the batch ``INCOMPLETE``. The child's shutdown
      coordinator already reported the failure and raised ``ResourceFailedError``, so it isn't reported here.
      The coordinator stores an outcome on the child before raising (see ``_run_shutdown_coordinator()``'s
      ``except Exception`` branch in ``lifecycle.py``), so that outcome is merged first and its reason, naming
      the step, wins.
    - A child that returns merges its own outcome in; one that is restart-unsafe makes the batch unsafe
      through the merge, with no outcome of its own.

    Outcomes merge in batch order, so among several children at the worst result the first one's reason
    is kept.
    """
    for child in batch:
        tighten_shutdown_deadline(child, deadline)
    # create_lifecycle_task(), not asyncio.gather()'s own implicit task creation: resource's task-cancel
    # stage has already finished here; see create_lifecycle_task()'s docstring.
    child_tasks = [
        create_lifecycle_task(child.shutdown(), name=f"resource:shutdown_propagate:{child.unique_name}")
        for child in batch
    ]
    results = await asyncio.gather(*child_tasks, return_exceptions=True)

    outcomes: list[ShutdownOutcome] = []
    for child, result in zip(batch, results, strict=True):
        if isinstance(result, BaseException):
            if (stored := child.shutdown_outcome) is not None:
                outcomes.append(stored)
            outcomes.append(incomplete_outcome(f"{child.unique_name}'s shutdown raised {failure_type_name(result)}"))
            continue
        outcomes.append(result)
    return merge_outcomes(*outcomes)
