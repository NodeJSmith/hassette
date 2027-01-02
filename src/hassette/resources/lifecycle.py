"""Module-level lifecycle state-transition functions for Hassette resources.

Lifecycle transitions are module-level functions taking the resource as first argument, so they
stay off App's public surface: they are invoked as ``handle_failed(resource, exc)`` instead of
``resource.handle_failed(exc)``.

Functions take a ``LifecycleMixin`` (in practice, always a ``Resource``) and read and write its
lifecycle state directly; the ``LifecycleMixin`` attribute docstrings describe each field.
"""

import asyncio
import threading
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
    from collections.abc import Callable, Coroutine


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


def start(resource: LifecycleMixin) -> asyncio.Task[None] | None:
    """Start the instance by spawning its coordinated ``initialize()`` front door in a task.

    Performs the same synchronous re-entry and restart-refusal checks the coordinator itself
    performs, then spawns a joiner task that calls the public ``initialize()`` front door.
    Deliberately does **not** assign ``_init_task`` here and does **not** reset shutdown
    state (``shutdown_event``, the stored shutdown outcome) — only an accepted initialization
    attempt inside the coordinator does that. See ``coordinate_initialize()``.

    The joiner is created outside the resource's own TaskBucket (the same lifecycle-owned task
    mechanism the coordinator and shutdown body use, not ``task_bucket.spawn()``): after a clean
    teardown the bucket is stage-finished, so it would cancel the joiner before it ran.

    Thread-safe: when called from a thread other than the event loop's own (e.g. a sync handler
    running on the dedicated sync-handler thread pool), re-dispatches itself onto the loop
    thread via ``call_soon_threadsafe`` and returns immediately, because the joiner is created by
    ``create_lifecycle_task()`` (see its docstring), which requires a running loop on the calling
    thread. Unlike ``spawn()``'s cross-thread path, this is pure fire-and-forget: the
    calling thread has already returned by the time the re-dispatched call actually runs, so a
    refusal raised at that point cannot propagate back to it; the refusal is reported where it
    is raised, like every refusal.

    ``loop_thread_id`` is ``None`` before ``run_forever()`` captures it -- only redispatches when
    positively known to be on a different thread, rather than treating "unknown" as "different."
    Comparing against ``None`` directly would redispatch on every call made before the loop
    starts (including from the correct future loop thread) and then crash on
    ``resource.hassette.loop`` (``RuntimeError: Event loop is not running``, since ``_loop`` and
    ``_loop_thread_id`` are set together).

    Returns:
        The task the current initialization attempt runs on, so a caller can join the attempt
        without starting a new one: the joiner this call spawned, the one a previous call left
        pending, or the in-flight ``_init_task``. Each raises ``ResourceFailedError`` when the
        attempt fails, already reported. ``None`` only on cross-thread redispatch, where no task exists yet.

    Raises:
        ResourceFailedError: The last shutdown left work that may still be running. Its ``original`` is the
            ``RestartRefusedError`` carrying the stored outcome. Reported before it is raised.
    """
    if redispatch_to_loop_thread(resource, start, "start"):
        return None

    reject_lifecycle_reentry(resource, "start")

    if resource._init_task is not None and not resource._init_task.done():
        resource.lifecycle_logger.debug("%s already started or running", resource.unique_name, stacklevel=2)
        return resource._init_task

    if completed_init_is_current(resource):
        resource.lifecycle_logger.debug("%s already initialized", resource.unique_name, stacklevel=2)
        return resource._init_task

    # A second guard, not a duplicate of the one above: _init_task is only assigned once the
    # joiner below actually runs coordinate_initialize(), which can be a turn or more later.
    # Without this check, a second start() call issued before that first turn would see
    # _init_task still None and spawn a second, redundant joiner. See _pending_start_task's
    # docstring for the shutdown-race this same field also closes.
    if resource._pending_start_task is not None and not resource._pending_start_task.done():
        resource.lifecycle_logger.debug("%s start already pending", resource.unique_name, stacklevel=2)
        return resource._pending_start_task

    outcome = resource._shutdown_outcome
    if outcome is not None and not outcome.is_restart_safe:
        raise refuse_restart(resource, outcome)

    resource.lifecycle_logger.debug("%s starting", resource.unique_name)
    joiner = create_lifecycle_task(resource.initialize(), name=f"resource:start:{resource.unique_name}")
    # The joiner raises only ResourceFailedError (the attempt's, or the refusal in coordinate_initialize()),
    # already reported, so a fire-and-forget start() only needs the exception marked retrieved.
    joiner.add_done_callback(mark_exception_retrieved)
    resource._pending_start_task = joiner

    def _clear_pending_start(task: asyncio.Task) -> None:
        if resource._pending_start_task is task:
            resource._pending_start_task = None

    joiner.add_done_callback(_clear_pending_start)
    return joiner


def cancel(resource: LifecycleMixin) -> None:
    """Cancel the main task of the instance, if it is running.

    Also cancels a still-pending ``start()`` joiner (``_pending_start_task``) when present --
    ``start()`` assigns that field synchronously but only assigns ``_init_task`` a turn or more
    later, once the joiner actually runs ``coordinate_initialize()``. Without this check, a
    ``cancel()`` called in the same event-loop turn as ``start()`` would see ``_init_task`` still
    ``None``, report nothing to cancel, and let the queued joiner go on to initialize the
    resource despite the cancellation request. Cancel-and-forget is safe here: ``cancel()`` is
    synchronous and cannot await the joiner the way the shutdown coordinator does, but the
    joiner's own ``add_done_callback(_clear_pending_start)`` (set up in ``start()``) clears
    ``_pending_start_task`` once it settles, and its ``mark_exception_retrieved()`` callback marks
    its exception retrieved.

    Thread-safe: mirrors ``start()``'s cross-thread redispatch (see its docstring) via
    ``call_soon_threadsafe`` when called off the loop thread. This is what preserves ordering
    for a sync handler that calls ``start(resource)`` immediately followed by
    ``cancel(resource)``: both redispatches land on the loop's ``call_soon`` queue in the same
    FIFO order they were submitted, so this cancel's redispatched callback always runs after
    that start's, and finds whatever start() actually set (``_pending_start_task`` or
    ``_init_task``) instead of racing ahead of the not-yet-processed start() callback and
    finding nothing to cancel.
    """
    if redispatch_to_loop_thread(resource, cancel, "cancel"):
        return

    cancelled_something = False

    if resource._pending_start_task is not None and not resource._pending_start_task.done():
        resource._pending_start_task.cancel()
        resource.lifecycle_logger.debug("%s cancelled pending start joiner", resource.unique_name)
        cancelled_something = True

    if resource._init_task and not resource._init_task.done():
        resource._init_task.cancel()
        resource.lifecycle_logger.debug("%s cancelled task", resource.unique_name)
        cancelled_something = True

    if not cancelled_something:
        resource.lifecycle_logger.debug("%s no running task to cancel", resource.unique_name)


def redispatch_to_loop_thread(resource: LifecycleMixin, fn: "Callable[[LifecycleMixin], object]", label: str) -> bool:
    """Schedule ``fn(resource)`` on the event loop thread when called from any other thread.

    Fire-and-forget: the calling thread does not wait. The one exception ``fn`` raises by design, the
    ``ResourceFailedError`` for ``start()``'s refusal, was reported where it was raised and is dropped here.
    Anything else is a bug and reaches the loop's callback exception handler. Calls are queued through
    ``call_soon_threadsafe``, so redispatches from one thread run in the order they were submitted.

    ``loop_thread_id`` is ``None`` before ``run_forever()`` captures it. Only a positively different
    thread redispatches; "unknown" runs inline, since ``resource.hassette.loop`` raises before the
    loop starts.

    Args:
        resource: The resource whose loop thread ``fn`` must run on.
        fn: The lifecycle function to re-invoke with ``resource``.
        label: The function's name, used in the debug line for a dropped refusal.

    Returns:
        ``True`` when the call was scheduled on the loop thread and the caller should return;
        ``False`` when the caller is already on the loop thread (or it is not known yet).
    """
    loop_thread_id = resource.hassette.loop_thread_id
    if loop_thread_id is None or threading.get_ident() == loop_thread_id:
        return False

    def _run_on_loop_thread() -> None:
        try:
            fn(resource)
        except ResourceFailedError:
            resource.lifecycle_logger.debug(
                "%s: %s() refused after re-dispatch onto the loop thread", resource.unique_name, label
            )

    resource.hassette.loop.call_soon_threadsafe(_run_on_loop_thread)
    return True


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

    For a lifecycle task whose failure was reported where it was raised (the init attempt, a ``start()`` joiner,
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

    Every public front door (``initialize()``, ``start()``, ``shutdown()``) calls this first, before creating,
    joining, or cancelling any lifecycle task, so a rejected call changes nothing.

    A call that can't be traced to the resource isn't recognized: one from a thread that doesn't copy the caller's
    context (``loop.run_in_executor()``, ``threading.Thread``), or a ``start()`` redispatched from another thread.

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

    True when ``_init_task`` finished without error or cancellation, no shutdown is in progress,
    and no shutdown has stored an outcome since. Initialization callers join that attempt instead
    of starting a second one, which would rerun the hooks and (for a ``Service``) orphan the first
    ``serve()`` task. A failed or cancelled attempt, or one followed by a restart-safe shutdown,
    is not current, so a new attempt starts. Neither is one whose shutdown is still running (its
    outcome isn't stored yet): the caller waits for that outcome in ``coordinate_initialize()``.
    """
    init_task = resource._init_task
    return (
        init_task is not None
        and init_task.done()
        and not init_task.cancelled()
        and init_task.exception() is None
        and not resource.shutting_down
        and resource._shutdown_outcome is None
    )


async def coordinate_initialize(resource: LifecycleMixin) -> None:
    """Coordinator front door for ``initialize()``.

    Every initialization path -- direct ``initialize()`` calls and ``start()``'s spawned
    joiner -- funnels through this function, so ``_init_task`` is authoritative for every
    attempt. In order, it:

    1. Rejects a re-entrant call.
    2. Waits for a running shutdown to finish.
    3. Refuses the restart if the stored shutdown outcome is restart-unsafe.
    4. Returns if the last completed initialization is still current.
    5. Joins the running attempt, or starts a new one, first clearing any state left by a restart-safe shutdown.
    """
    reject_lifecycle_reentry(resource, "initialize")

    shutdown_task = resource._shutdown_task
    if shutdown_task is not None and not shutdown_task.done():
        # Initialization requested during shutdown waits for that shutdown outcome before
        # deciding whether a new incarnation may start.
        await asyncio.shield(shutdown_task)

    outcome = resource._shutdown_outcome
    if outcome is not None and not outcome.is_restart_safe:
        raise refuse_restart(resource, outcome)

    if completed_init_is_current(resource):
        return

    init_task = resource._init_task
    if init_task is None or init_task.done():
        if resource._shutdown_outcome is not None:
            # First accepted initialization after a restart-safe teardown: consume the outcome
            # and clear what the completed shutdown set, including the bucket's stage-finished flag.
            resource._shutdown_outcome = None
            resource._shutdown_task = None
            resource._shutdown_deadline = None
            resource._skip_own_shutdown_hooks = False
            resource.task_bucket.reset_for_restart()
            resource.shutdown_event.clear()
        init_task = create_lifecycle_task(
            resource._initialize_body(), name=f"resource:initialize:{resource.unique_name}"
        )
        # The body reports its own failures and ends with ResourceFailedError (fail_attempt()); a caller that
        # stops waiting still needs the exception marked retrieved.
        init_task.add_done_callback(mark_exception_retrieved)
        resource._init_task = init_task

    await asyncio.shield(init_task)


async def _cancel_pending_start(resource: "LifecycleMixin") -> None:
    """Cancel and await a still-queued ``start()`` joiner (``_pending_start_task``), if any.

    Safe to call whether or not the joiner has had an event-loop turn yet: cancelling before its
    first turn prevents the coroutine body (including ``coordinate_initialize()``'s synchronous
    admission mutations) from ever running at all, and cancelling it mid-flight is observed here
    by waiting for it to finish. See ``_pending_start_task``'s docstring for the shutdown race
    this closes.

    The wait uses ``asyncio.wait()``, which never raises the joiner's outcome, so a
    ``CancelledError`` raised here can only be a cancellation of the *caller* and propagates. Awaiting
    the joiner directly under ``suppress(asyncio.CancelledError)`` would swallow that cancellation
    along with the joiner's.
    The joiner's own exception is not re-raised: the attempt it joined already reported it.
    """
    pending_start = resource._pending_start_task
    if pending_start is not None and not pending_start.done():
        pending_start.cancel()
        await asyncio.wait([pending_start])
    resource._pending_start_task = None


async def _observe_active_initializer(
    resource: "LifecycleMixin", cancelled_start: "asyncio.Task[None] | None"
) -> str | None:
    """Cancel and bound-observe an active ``_init_task`` before shutdown hooks run.

    Waits first for ``cancelled_start``, the ``start()`` joiner ``coordinate_shutdown()`` cancelled
    when it began this attempt, so it has finished unwinding before shutdown hooks run. That wait
    uses ``asyncio.wait()`` for the reason given in ``_cancel_pending_start()``. Never touches
    ``_pending_start_task``: a joiner there was queued after shutdown began, and waits for this
    attempt's outcome in ``coordinate_initialize()``. Cancelling a joiner never affects an
    ``_init_task`` it already created, because it awaits that task through ``asyncio.shield()``; the
    check below owns ``_init_task``.

    Returns the initializer's task name when it was still pending after the bounded wait (the coordinator
    names it in the outcome's ``still_running``), ``None`` otherwise (including when there was no active
    initializer to observe).
    """
    if cancelled_start is not None:
        await asyncio.wait([cancelled_start])

    init_task = resource._init_task
    if init_task is None or init_task.done():
        return None

    init_task.cancel()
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
    # outcome here, since it was cancelled a few lines up) -- retrieving it just marks the
    # exception as observed so it doesn't surface as an "exception was never retrieved" warning.
    with suppress(asyncio.CancelledError):
        init_task.exception()
    return None


async def _run_shutdown_coordinator(
    resource: "LifecycleMixin", cancelled_start: "asyncio.Task[None] | None"
) -> ShutdownOutcome:
    """Body of the shutdown coordinator task (``_shutdown_task``).

    Cancels and observes an active initializer, transitions status and requests shutdown, then waits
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

        pending_initializer = await _observe_active_initializer(resource, cancelled_start)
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
        # always produces an outcome" invariant coordinate_initialize()'s restart refusal relies on holds even when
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

    Creating the task also cancels a ``start()`` joiner queued before this attempt and takes it out of
    ``_pending_start_task``, in the same synchronous step. A ``start()`` issued from then on, with
    no initializer still running, queues a joiner of its own, which waits for this attempt's outcome
    instead of being cancelled with the earlier one. The coordinator waits for the cancelled joiner to finish.

    A completed ``_shutdown_task`` is reused as-is *unless* ``start()`` has queued a joiner
    (``_pending_start_task``) that has not run ``coordinate_initialize()`` yet -- ``_shutdown_task``
    only gets cleared once that joiner's accepted attempt actually runs (see
    ``coordinate_initialize()``), which can be a full event-loop turn later. Without cancelling that
    joiner here too, this call would return the already-stored clean outcome while the still-queued
    joiner goes on to initialize the resource behind its back, leaving it running after an explicit
    shutdown already returned. ``_cancel_pending_start()`` does that, and the full coordinator/body
    is deliberately not rerun: this attempt has already completed, and rerunning it would fire
    ``on_shutdown()`` hooks and emit STOPPED a second time, violating this method's own "never
    reruns hooks" contract above.
    """
    reject_lifecycle_reentry(resource, "shutdown")

    task = resource._shutdown_task
    if task is None:
        cancelled_start = resource._pending_start_task
        resource._pending_start_task = None
        if cancelled_start is not None:
            cancelled_start.cancel()
        task = create_lifecycle_task(
            _run_shutdown_coordinator(resource, cancelled_start), name=f"resource:shutdown:{resource.unique_name}"
        )
        # The coordinator reports its own failure (its outer except); callers that stop waiting still need the
        # exception marked retrieved.
        task.add_done_callback(mark_exception_retrieved)
        resource._shutdown_task = task
    elif task.done():
        await _cancel_pending_start(resource)

    return await asyncio.shield(task)
