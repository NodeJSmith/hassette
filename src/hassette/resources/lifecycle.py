"""Module-level lifecycle state-transition functions for Hassette resources.

Lifecycle transitions are module-level functions taking the resource as first argument, so they
stay off App's public surface: they are invoked as ``handle_failed(resource, exc)`` instead of
``resource.handle_failed(exc)``.

Functions take a ``LifecycleMixin`` (in practice, always a ``Resource``) and read and write its
lifecycle state directly; the ``LifecycleMixin`` attribute docstrings describe each field.
"""

import asyncio
import typing
from contextlib import suppress
from typing import Any

from hassette_wire import ResourceStatus

from hassette.events import HassetteServiceEvent
from hassette.exceptions import LifecycleReentryError, ResourceFailedError, RestartRefusedError
from hassette.resources.failure_report import report_when_done
from hassette.resources.mixins import LifecycleMixin
from hassette.resources.shutdown_deadline import elapsed_since, format_bound, shutdown_hook_bound
from hassette.resources.shutdown_outcome import ShutdownOutcome, incomplete_outcome, merge_outcomes
from hassette.types.enums import TERMINAL_STATUSES
from hassette.utils.exception_utils import failure_type_name

if typing.TYPE_CHECKING:
    from collections.abc import Coroutine

LOOP_THREAD_HOP = "self.hassette.loop.call_soon_threadsafe()"
"""What an off-thread ``start()`` or ``cancel()`` is told to go through instead."""


def is_top_level(resource: LifecycleMixin) -> bool:
    """Whether the resource is one of Hassette's own services: a direct child of the root.

    The root is its own parent, so it needs ruling out separately.
    """
    root: Any = resource.hassette
    return resource.parent is root and resource is not root


def create_service_status_event(
    resource: LifecycleMixin,
    status: ResourceStatus,
    exception: BaseException | None = None,
) -> HassetteServiceEvent:
    """Build a service-status event from the resource's current state.

    Args:
        resource: The resource emitting the event.
        status: The new lifecycle status.
        exception: Optional exception that triggered the transition.
    """
    return HassetteServiceEvent.from_service_status(
        resource_name=resource.class_name,
        role=resource.role,
        status=status,
        previous_status=resource._previous_status,
        exception=exception,
        ready=resource.is_ready(),
        ready_phase=resource._ready_reason,
        top_level=is_top_level(resource),
    )


def mark_ready(resource: LifecycleMixin, reason: str | None = None) -> None:
    """Mark the instance as ready.

    Args:
        resource: The resource to mark ready.
        reason: Optional reason for readiness.
    """
    if resource.ready_event.is_set():
        resource.lifecycle_logger.debug("%s already ready, skipping reason %s", resource.unique_name, reason)
        return
    resource.lifecycle_logger.debug("ready: %s", reason or "no reason provided")
    resource._ready_reason = reason
    resource.ready_event.set()


def mark_not_ready(resource: LifecycleMixin, reason: str | None = None) -> None:
    """Mark the instance as not ready.

    Args:
        resource: The resource to mark not ready.
        reason: Optional reason for lack of readiness.
    """
    if not resource.ready_event.is_set():
        resource.lifecycle_logger.debug("%s already not ready, skipping reason %s", resource.unique_name, reason)
        return

    resource._ready_reason = reason
    resource.ready_event.clear()


def set_ready_reason(resource: LifecycleMixin, reason: str | None) -> None:
    """Replace the readiness reason without changing readiness.

    For a resource whose readiness stays fixed while the status it reports changes, such as
    ``WebsocketService`` showing the Home Assistant connection's state.

    Args:
        resource: The resource whose reason to replace.
        reason: The new reason.
    """
    resource._ready_reason = reason


def request_shutdown(resource: LifecycleMixin, reason: str | None = None) -> None:
    """Set the sticky shutdown flag. Idempotent."""
    if not resource.shutdown_event.is_set():
        resource.lifecycle_logger.debug(
            "%s shutdown requested: %s", resource.unique_name, reason or "no reason", stacklevel=2
        )
        resource.shutdown_event.set()
    # clear readiness early so callers back off
    mark_not_ready(resource, reason or "shutdown requested")


def skip_own_shutdown_hooks(resource: LifecycleMixin) -> None:
    """Make the next shutdown attempt skip ``resource``'s own shutdown hooks (not its children's).

    Called by the operation's owner before ``shutdown()``; see ``LifecycleMixin._skip_own_shutdown_hooks``.
    """
    resource._skip_own_shutdown_hooks = True


def start(resource: LifecycleMixin) -> asyncio.Task[None]:
    """Start the instance: join its current initialization attempt, or create one.

    The attempt's task is created and recorded as ``_init_task`` before this returns, so a ``cancel()`` or
    ``shutdown()`` called right after it finds the task and cancels it, even before its first turn.

    Call it on the event loop's thread, and not while the resource is shutting down. To restart a resource,
    await ``shutdown()`` first.

    Returns:
        The task the current initialization attempt runs on, so a caller can await it. It raises
        ``ResourceFailedError`` when the attempt fails, already reported. It is the attempt itself: cancelling
        it cancels the initialization, so wrap it in ``asyncio.shield()`` before a wait that cancels on timeout.

    Raises:
        LifecycleReentryError: Called from the resource's own work; see ``reject_lifecycle_reentry()``.
        ResourceFailedError: The last shutdown left work that may still be running. Its ``original`` is the
            ``RestartRefusedError`` carrying the stored outcome. Reported before it is raised.
        RuntimeError: Called off the event loop's thread, or while the resource is shutting down.
    """
    resource.task_bucket.require_loop_thread("start()", LOOP_THREAD_HOP)
    reject_lifecycle_reentry(resource, "start")
    return join_or_create_attempt(resource)


def cancel(resource: LifecycleMixin) -> None:
    """Cancel the instance's initialization attempt, if one is running.

    Synchronous, so it returns before the attempt has finished unwinding. Call it on the event loop's thread.

    Raises:
        RuntimeError: Called off the event loop's thread.
    """
    # Without this check, a cancel() from another thread raises nothing and may not wake the loop.
    resource.task_bucket.require_loop_thread("cancel()", LOOP_THREAD_HOP)

    if resource._init_task is None or resource._init_task.done():
        resource.lifecycle_logger.debug("%s no running task to cancel", resource.unique_name)
        return

    resource._init_task.cancel()
    resource.lifecycle_logger.debug("%s cancelled task", resource.unique_name)


async def handle_stop(resource: LifecycleMixin) -> None:
    """Transition the resource to STOPPED and emit a status event.

    Args:
        resource: The resource to stop.
    """
    if resource.status in TERMINAL_STATUSES:
        resource.lifecycle_logger.debug("%s already stopped", resource.unique_name, stacklevel=2)
        return

    resource.lifecycle_logger.debug("%s stopping", resource.unique_name, stacklevel=2)
    resource.status = ResourceStatus.STOPPED
    mark_not_ready(resource, "Stopped")
    event = create_service_status_event(resource, ResourceStatus.STOPPED)
    await resource.hassette.send_event(event)


async def handle_failed(resource: LifecycleMixin, exception: BaseException) -> None:
    """Transition the resource to FAILED and emit a status event. Never reports the failure, and never raises.

    A status event that fails to build or send is a failure of its own: ``send_failure_status()`` reports it and
    returns.

    The caller that absorbs the failure reports it first, through ``Hassette.report_failure``: one reporter per
    failure, and a status transition isn't one. A cancellation is logged at WARNING (whoever cancelled owns that
    outcome) and still transitions to FAILED. A failure arriving on a resource that already reached a terminal
    status changes nothing (it doesn't un-stop it) and is logged at DEBUG.

    Args:
        resource: The resource that failed.
        exception: The exception that caused the failure, carried on the status event.
    """
    if resource.status in TERMINAL_STATUSES:
        # A late error on an already-stopped resource, e.g. a submit-after-shutdown error ("cannot schedule
        # new futures after shutdown") during teardown. Every other state keeps failing normally: callers do
        # invoke handle_failed() on a not-yet-started resource.
        resource.lifecycle_logger.debug(
            "%s already terminal (%s); not marking FAILED: %s",
            resource.unique_name,
            resource.status,
            failure_type_name(exception),
            stacklevel=2,
        )
        return

    if isinstance(exception, asyncio.CancelledError):
        resource.lifecycle_logger.warning("%s was cancelled", resource.unique_name, stacklevel=2)

    if resource.status == ResourceStatus.FAILED:
        return
    resource.status = ResourceStatus.FAILED
    mark_not_ready(resource, "Failed")
    await send_failure_status(resource, ResourceStatus.FAILED, exception)


async def handle_running(resource: LifecycleMixin) -> None:
    """Transition the resource to RUNNING and emit a status event.

    Args:
        resource: The resource that is now running.
    """
    if resource.status == ResourceStatus.RUNNING:
        resource.lifecycle_logger.debug("%s already running", resource.unique_name, stacklevel=2)
        return

    resource.lifecycle_logger.debug("%s running", resource.unique_name, stacklevel=2)
    resource.status = ResourceStatus.RUNNING
    resource.hassette.record_service_status(resource)
    event = create_service_status_event(resource, ResourceStatus.RUNNING)
    await resource.hassette.send_event(event)


async def handle_starting(resource: LifecycleMixin) -> None:
    """Transition the resource to STARTING and emit a status event.

    Args:
        resource: The resource that is starting.
    """
    if resource.status == ResourceStatus.STARTING:
        resource.lifecycle_logger.debug("%s already starting", resource.unique_name, stacklevel=2)
        return
    resource.lifecycle_logger.debug("%s starting", resource.unique_name, stacklevel=2)
    resource.status = ResourceStatus.STARTING
    event = create_service_status_event(resource, ResourceStatus.STARTING)
    await resource.hassette.send_event(event)


async def handle_crash(resource: LifecycleMixin, exception: Exception) -> None:
    """Transition the resource to CRASHED and emit a status event. Never reports the failure, and never raises.

    The caller reports the crash first, as with ``handle_failed()``. A status event that fails to build or send is
    reported by ``send_failure_status()`` as a failure of its own. A crash arriving on a resource that already
    reached a terminal status changes nothing (it doesn't un-stop it) and is logged at DEBUG.

    Args:
        resource: The resource that crashed.
        exception: The exception that caused the crash, carried on the status event.
    """
    if resource.status in TERMINAL_STATUSES:
        # A serve() that outlived its shutdown bound can still raise after the service is STOPPED.
        resource.lifecycle_logger.debug(
            "%s already terminal (%s); not marking CRASHED: %s",
            resource.unique_name,
            resource.status,
            failure_type_name(exception),
            stacklevel=2,
        )
        return

    if resource.status == ResourceStatus.CRASHED:
        resource.lifecycle_logger.debug("%s already in crashed state", resource.unique_name, stacklevel=2)
        return

    resource.status = ResourceStatus.CRASHED
    mark_not_ready(resource, "Crashed")
    await send_failure_status(resource, ResourceStatus.CRASHED, exception)


async def send_failure_status(resource: LifecycleMixin, status: ResourceStatus, exception: BaseException) -> None:
    """Keep the error on the resource, record the change, and emit the FAILED or CRASHED status event.

    An error building or sending the event is reported as a failure of its own.

    The failure being recorded was already reported by the caller, which re-raises it or carries on. Letting the
    status error escape would replace that failure on the way out with one nobody reports, so it is absorbed and
    reported here instead. Cancellation is not an ``Exception`` and still propagates.
    """
    resource._status_error = exception
    resource.hassette.record_service_status(resource)
    try:
        event = create_service_status_event(resource, status, exception)
        await resource.hassette.send_event(event)
    except Exception as status_exc:
        resource.hassette.report_failure(resource, status_exc, note=f"emitting its {status} status event raised")


async def fail_attempt(resource: LifecycleMixin, exception: Exception) -> ResourceFailedError:
    """Report an init attempt's failure, transition ``resource`` to FAILED, and return the error to raise.

    ``_initialize_body()`` raises what it returns from the one catch around the whole attempt. Reporting and
    converting happen here together, so the attempt's task, and every caller of ``initialize()``, ends with an
    already-reported ``ResourceFailedError`` chained from ``exception``. When ``exception`` is itself one (a child's
    ``initialize()``, or a hook that awaited another resource's front door), the failure channel logs one WARNING
    naming that resource instead of a second traceback.
    """
    resource.hassette.report_failure(resource, exception)
    await handle_failed(resource, exception)
    return ResourceFailedError(resource.unique_name, "initialize", exception)


def refuse_restart(resource: LifecycleMixin, outcome: ShutdownOutcome) -> ResourceFailedError:
    """Report a ``RestartRefusedError`` for ``resource`` and return the ``ResourceFailedError`` to raise.

    The refusal is raised before any attempt exists, so the front door that raises it is its reporter: the plain
    ``RestartRefusedError`` is reported here at ERROR, and the returned wrapper (chained from it, ``original`` set
    to it) tells every receiving site it was already reported.
    """
    refusal = RestartRefusedError(resource.unique_name, outcome)
    resource.hassette.report_failure(resource, refusal)
    return ResourceFailedError(resource.unique_name, "initialize", refusal)


def mark_exception_retrieved(task: asyncio.Task[Any]) -> None:
    """Done-callback that marks ``task``'s exception retrieved without reporting it.

    For a lifecycle task whose failure was reported where it was raised (the init attempt,
    the shutdown coordinator): a ``ResourceFailedError``, or a non-``Exception`` failure ``_initialize_body()``
    reported before re-raising it. Lifecycle tasks bypass TaskBucket
    ownership, so an unretrieved exception would otherwise reach asyncio's "exception was never retrieved" log when
    the task is collected. It doesn't hand the exception to the channel: the callback runs whether or not a caller
    awaited the task, and an awaiter that absorbs the exception already hands it there.
    """
    if not task.cancelled():
        task.exception()


def reject_lifecycle_reentry(resource: LifecycleMixin, method_name: str) -> None:
    """Raise ``LifecycleReentryError`` when a lifecycle front door is called from the resource's own work.

    That work is either of:

    - the resource's own initialization coordinator, shutdown coordinator, or shutdown body. The calling task
      *is* the one the front door would join or cancel.
    - a task its shutdown would cancel (``owns_task()``): a handler, a job, or anything they start. ``shutdown()``
      would cancel its own caller partway through; the other two are rejected under the same rule.

    Every public front door (``initialize()``, ``start()``, ``shutdown()``) calls this before creating,
    joining, or cancelling any lifecycle task, so a rejected call changes nothing.

    A call that can't be traced to the resource isn't recognized: one from a thread that doesn't copy the caller's
    context (``loop.run_in_executor()``, ``threading.Thread``).

    Args:
        resource: The resource whose front door was called.
        method_name: The name of the front-door method performing the check, used in the
            raised error's message.
    """
    current = asyncio.current_task()
    if current is None:
        return
    if current in (resource._init_task, resource._shutdown_task, resource._shutdown_body_task) or owns_task(
        resource, current
    ):
        raise LifecycleReentryError(resource.unique_name, method_name)


def owns_task(resource: LifecycleMixin, task: asyncio.Task[Any]) -> bool:
    """Whether shutting ``resource`` down would cancel ``task``: its bucket or a descendant's tracks it.

    Reads the buckets themselves, not ``CURRENT_BUCKET`` in the task's context. A lifecycle task created while an
    app's handler runs inherits that context, but no bucket tracks it, so it may still stop the app.
    """
    return resource.task_bucket.tracks(task) or any(owns_task(child, task) for child in resource.children)


def create_lifecycle_task(coro: "Coroutine[Any, Any, Any]", *, name: str) -> asyncio.Task:
    """Create a lifecycle-owned task outside TaskBucket ownership.

    Uses the ``asyncio.Task`` constructor directly (not ``loop.create_task()``), the same mechanism
    Hassette's own task factory (``make_task_factory``) uses internally, so the loop's factory never adds
    the task to whichever TaskBucket is current in context. The shutdown body cancels TaskBucket work, so
    a coordinator or body task in that bucket would cancel itself.

    ``shutdown_batch()`` (operations.py) and ``gather_all()`` (core/app_lifecycle/instances.py) use it for
    each child shutdown they gather: those run after the parent's task-cancel stage, and a task arriving in
    a bucket whose stage has finished is logged with a WARNING and cancelled before it runs (``TaskBucket.add``).
    """
    loop = asyncio.get_running_loop()
    return asyncio.Task(coro, loop=loop, name=name)


def completed_init_is_current(resource: LifecycleMixin) -> bool:
    """Whether the resource's last initialization attempt succeeded and is still its current one.

    True when ``_init_task`` finished without error or cancellation and no shutdown has stored an outcome
    since. The caller has already ruled out a running shutdown, whose outcome isn't stored yet.

    Initialization callers join that attempt instead of starting a second one, which would rerun the hooks
    and (for a ``Service``) orphan the first ``serve()`` task. A failed or cancelled attempt, or one followed
    by a restart-safe shutdown, is not current, so a new attempt starts.
    """
    init_task = resource._init_task
    return (
        init_task is not None
        and init_task.done()
        and not init_task.cancelled()
        and init_task.exception() is None
        and resource._shutdown_outcome is None
    )


async def coordinate_initialize(resource: LifecycleMixin) -> None:
    """Coordinator front door for ``initialize()``.

    Rejects a re-entrant call, then joins or creates the attempt (``join_or_create_attempt()``) and waits
    for it. Shielded, so a caller that stops waiting doesn't cancel an attempt others may have joined.
    """
    reject_lifecycle_reentry(resource, "initialize")

    await asyncio.shield(join_or_create_attempt(resource))


def join_or_create_attempt(resource: LifecycleMixin) -> asyncio.Task[None]:
    """Return the resource's current initialization attempt, creating one if there is none to join.

    Every initialization path -- direct ``initialize()`` calls and ``start()`` -- funnels through this
    function, so ``_init_task`` is authoritative for every attempt. Synchronous, so choosing, creating and
    recording the attempt is atomic on the event loop.

    Raises while a shutdown is running rather than waiting for it: a waiting caller would restart the resource
    even if ``shutdown()`` were called again in the meantime. Refuses when the stored shutdown outcome is
    restart-unsafe. Otherwise joins the attempt that is running or completed and still current, or creates
    one, first clearing any state left by a restart-safe shutdown.

    Raises:
        ResourceFailedError: The restart was refused; see ``refuse_restart()``.
        RuntimeError: The resource is shutting down.
    """
    if resource.shutting_down:
        raise RuntimeError(f"{resource.unique_name} can't start while it is shutting down. Await its shutdown() first.")

    outcome = resource._shutdown_outcome
    if outcome is not None and not outcome.is_restart_safe:
        raise refuse_restart(resource, outcome)

    init_task = resource._init_task
    if init_task is not None and (not init_task.done() or completed_init_is_current(resource)):
        resource.lifecycle_logger.debug("%s already started or running", resource.unique_name)
        return init_task

    if outcome is not None:
        # First accepted initialization after a restart-safe teardown: consume the outcome
        # and clear what the completed shutdown set, including the bucket's stage-finished flag.
        resource._shutdown_outcome = None
        resource._shutdown_task = None
        resource._shutdown_deadline = None
        resource._skip_own_shutdown_hooks = False
        resource.task_bucket.reset_for_restart()
        resource.shutdown_event.clear()
    init_task = create_lifecycle_task(resource._initialize_body(), name=f"resource:initialize:{resource.unique_name}")
    # The body reports its own failures and ends with ResourceFailedError (fail_attempt()); a caller that
    # stops waiting, or never waits, still needs the exception marked retrieved.
    init_task.add_done_callback(mark_exception_retrieved)
    resource._init_task = init_task
    return init_task


async def _observe_active_initializer(resource: "LifecycleMixin") -> str | None:
    """Bound-observe an active ``_init_task``, which ``coordinate_shutdown()`` cancelled, before shutdown hooks run.

    Returns the initializer's task name when it was still pending after the bounded wait (the coordinator
    names it in the outcome's ``still_running``), ``None`` otherwise (including when there was no active
    initializer to observe).
    """
    init_task = resource._init_task
    if init_task is None or init_task.done():
        return None

    timeout = shutdown_hook_bound(resource)
    observe_start = asyncio.get_running_loop().time()
    _done, pending = await asyncio.wait([init_task], timeout=timeout)
    resource.lifecycle_logger.debug(
        "%s: initializer observation completed in %.2fs (%s bound)",
        resource.unique_name,
        elapsed_since(observe_start),
        format_bound(timeout),
    )
    if pending:
        return init_task.get_name()

    # init_task.exception() raises CancelledError if the task was cancelled (the expected
    # outcome here, since coordinate_shutdown() cancelled it) -- retrieving it just marks the
    # exception as observed so it doesn't surface as an "exception was never retrieved" warning.
    with suppress(asyncio.CancelledError):
        init_task.exception()
    return None


async def _run_shutdown_coordinator(resource: "LifecycleMixin") -> ShutdownOutcome:
    """Body of the shutdown coordinator task (``_shutdown_task``).

    Waits for an active initializer to unwind, transitions status and requests shutdown, then waits
    for the class-specific ``_shutdown_body()`` without a bound of its own: the leaves inside the body
    bound themselves against the attempt's deadline, and only the operation's owner walks away from a
    body that outlives it (by force-terminating the resource). Stores and returns the merged outcome.

    If something external cancels this coordinator task directly (``_force_terminal()`` does this
    from the operation's owner, or for an unresponsive child from an ancestor's own shutdown body --
    see ``Resource._force_terminal()``), the cancellation is converted to a normal return *only* when an
    outcome was already stored before the cancellation was requested -- normally the restart-unsafe one
    ``_force_terminal()`` stores before it cancels. Every joined caller then receives that outcome rather
    than ``CancelledError``. A cancellation with no stored outcome is a genuine error and propagates
    normally.
    """
    try:
        coordinator_start = asyncio.get_running_loop().time()

        pending_initializer = await _observe_active_initializer(resource)
        if pending_initializer is not None:
            resource.lifecycle_logger.warning(
                "%s: shutdown proceeding while initialization is still running and did not "
                "observe cancellation -- init and shutdown may now race on shared state",
                resource.unique_name,
            )

        if resource._status not in TERMINAL_STATUSES:
            resource.status = ResourceStatus.STOPPING
        request_shutdown(resource, f"{resource.unique_name} shutdown")

        body_task = create_lifecycle_task(
            resource._shutdown_body(), name=f"resource:shutdown_body:{resource.unique_name}"
        )
        report_when_done(body_task, resource)
        resource._shutdown_body_task = body_task

        # asyncio.wait, not a bare await: cancelling this coordinator must not cancel the body
        # through the await -- the CancelledError branch below decides that.
        await asyncio.wait([body_task])
        try:
            outcome = body_task.result()
        except asyncio.CancelledError:  # noqa: ASYNC103
            # Body cancellation is an outcome for this coordinator, not a fatal event for it: convert to
            # INCOMPLETE instead of propagating.
            outcome = incomplete_outcome(f"{resource.unique_name}'s shutdown body was cancelled")
        except Exception as exc:
            # Reported by the body task's report_when_done() (installed above), which also covers a body that
            # fails after its coordinator has been walked away from.
            outcome = incomplete_outcome(f"{resource.unique_name}'s shutdown body raised {failure_type_name(exc)}")

        if pending_initializer is not None:
            outcome = merge_outcomes(outcome, ShutdownOutcome(still_running=(pending_initializer,)))
    except asyncio.CancelledError:  # noqa: ASYNC103 — re-raised below when no outcome was stored first
        existing = resource._shutdown_outcome
        if existing is None:
            raise
        body_task = resource._shutdown_body_task
        if body_task is not None and not body_task.done():
            body_task.cancel()
        # An outcome (normally _force_terminal()'s) was stored before this coordinator was cancelled, so
        # every joined caller gets that outcome instead of CancelledError.
        return existing  # noqa: ASYNC104
    except Exception as exc:
        # Anything else escaping the try body (observing the initializer, requesting shutdown, reading a config
        # value) makes the outcome INCOMPLETE, as a raising shutdown body does above, so the "a completed attempt
        # always produces an outcome" invariant join_or_create_attempt()'s restart refusal relies on holds even when
        # the coordinator fails outside the body.
        #
        # This branch is the failure's one reporter: it reports, then raises the already-reported
        # ResourceFailedError to every caller.
        outcome = incomplete_outcome(f"{resource.unique_name}'s shutdown coordinator raised {failure_type_name(exc)}")
        existing = resource._shutdown_outcome
        if existing is not None:
            outcome = merge_outcomes(existing, outcome)
        resource._shutdown_outcome = outcome
        resource.hassette.report_failure(resource, exc)
        raise ResourceFailedError(resource.unique_name, "shutdown", exc)  # noqa: B904 — the constructor chains it

    # A retained body task (or a concurrent _force_terminal() call) may already have stored
    # an outcome on this attempt (e.g. a forced terminal) before this point is reached. Merge
    # rather than overwrite so a later completion can only make it worse, never better.
    existing = resource._shutdown_outcome
    if existing is not None:
        outcome = merge_outcomes(existing, outcome)

    resource.lifecycle_logger.debug(
        "%s: shutdown coordinator completed in %.2fs",
        resource.unique_name,
        elapsed_since(coordinator_start),
    )
    resource._shutdown_outcome = outcome
    return outcome


async def coordinate_shutdown(resource: LifecycleMixin) -> ShutdownOutcome:
    """Coordinator front door for ``shutdown()``.

    Creates ``_shutdown_task`` exactly once per shutdown attempt; every caller (concurrent or
    repeated) shields and awaits that same task, so a repeated call after completion returns
    the stored outcome without rerunning hooks. Task selection and assignment happen without an
    intervening ``await`` so the check-and-create step is atomic on the event loop.

    The call that creates the task cancels a running ``_init_task`` in the same synchronous step, so an
    initialization that hasn't had its first turn yet never runs. The coordinator then waits for it to
    unwind. A later call has nothing to cancel: no initialization can start while the shutdown runs, and the
    first one that consumes its outcome clears ``_shutdown_task``, so the next call creates a new coordinator.

    ``_shutdown_task`` stays set after it completes, until the next accepted attempt in
    ``join_or_create_attempt()`` clears it, so a completed task is reused as-is. Rerunning the
    coordinator would fire ``on_shutdown()`` hooks and emit STOPPED a second time.
    """
    reject_lifecycle_reentry(resource, "shutdown")

    task = resource._shutdown_task
    if task is None:
        if resource._init_task is not None and not resource._init_task.done():
            resource._init_task.cancel()
        task = create_lifecycle_task(
            _run_shutdown_coordinator(resource), name=f"resource:shutdown:{resource.unique_name}"
        )
        # The coordinator reports its own failure (its outer except); callers that stop waiting still need the
        # exception marked retrieved.
        task.add_done_callback(mark_exception_retrieved)
        resource._shutdown_task = task

    return await asyncio.shield(task)
