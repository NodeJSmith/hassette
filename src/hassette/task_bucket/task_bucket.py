import asyncio
import functools
import sys
import threading
import typing
from collections.abc import Awaitable, Callable, Coroutine
from concurrent.futures import Future
from concurrent.futures import TimeoutError as CfTimeoutError  # aliased to distinguish from builtin TimeoutError
from typing import Any, ParamSpec, TypeVar, cast, overload

from hassette_wire import LogLevel

from hassette import context as ctx
from hassette.const.misc import NOT_PROVIDED, FalseySentinel
from hassette.resources.base import Resource, register_task_bucket_factory
from hassette.resources.lifecycle import mark_ready
from hassette.resources.shutdown_deadline import elapsed_since
from hassette.types.types import CoroLikeT
from hassette.utils.func_utils import is_async_callable
from hassette.utils.loop_guard import guard_not_in_event_loop
from hassette.utils.source_capture import CALLER_REGISTRATION_SOURCE, capture_registration_source

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.core.sync_executor import SyncExecutor

# How long a non-loop thread waits in spawn() for the loop to hand back the created task.
_CROSS_THREAD_SPAWN_TIMEOUT_SECONDS = 10.0
# Attribute on a task naming the bucket that admitted it; set by TaskBucket.add, read by owning_bucket.
_OWNER_ATTR = "_hassette_bucket"
# asyncio's default task-name prefix; the task factory replaces such names with the coroutine's name.
_ASYNCIO_DEFAULT_TASK_NAME_PREFIX = "Task-"
# Attribute marking the loop hooks install_loop_hooks() installs, so a loop that has them isn't wrapped twice.
_HOOKS_MARKER_ATTR = "_hassette_loop_hook"

T = TypeVar("T")
P = ParamSpec("P")
R = TypeVar("R")


class TaskBucket(Resource):
    """Track and clean up a set of tasks for a service/app.

    A bucket never raises for a task, but once its owner's shutdown stage has finished it cancels each arriving
    task its own context chose before it runs (see :meth:`add`); owners that must not start work once stopped can check
    ``shutdown_stage_finished`` first. A failure of one of its tasks is reported (``Hassette.report_failure``,
    with the bucket's owner) only when nobody retrieved the exception, by the loop exception handler from
    ``make_exception_handler``; awaiting a task, or ``gather(..., return_exceptions=True)``, handles it.
    """

    is_task_bucket = True

    _tasks: set[asyncio.Task[Any]]

    _sync_executor: "SyncExecutor"

    _slots: asyncio.Semaphore | None
    """Concurrency gate for ``spawn()``-ed work, or ``None`` when unbounded (the default)."""

    _shutdown_stage_finished: bool
    """Whether the owner's task-cancel shutdown stage has finished (or the owner was force-terminated).

    Set by ``mark_shutdown_stage_finished()``, cleared by ``reset_for_restart()``. A task arriving while it is
    set is logged with a WARNING and, when its own context chose this bucket, cancelled before it runs (see
    ``add``). Owners that must not start work once stopped check it.
    """

    def __init__(
        self,
        hassette: "Hassette",
        *,
        parent: Resource | None = None,
        sync_executor: "SyncExecutor",
        max_tasks: int | None = None,
    ) -> None:
        """Create a task bucket.

        Args:
            hassette: The owning Hassette instance.
            parent: Parent resource, if any.
            sync_executor: Executor backing :meth:`run_in_thread`.
            max_tasks: Upper bound on how many ``spawn()``-ed coroutines run concurrently. ``None``
                (the default) means unbounded. ``spawn()`` stays synchronous: the task is created
                and tracked immediately, but its coroutine waits for a free slot before running, so
                ``len(bucket)`` can exceed ``max_tasks``. Tasks that join the bucket through the
                task factory or :meth:`add` are tracked but not gated. A spawned coroutine that awaits
                another task spawned into the same bounded bucket can deadlock once every slot is held.

        Raises:
            ValueError: If ``max_tasks`` is not ``None`` or a positive ``int`` (``bool`` is rejected).
        """
        if max_tasks is not None and (isinstance(max_tasks, bool) or not isinstance(max_tasks, int) or max_tasks < 1):
            raise ValueError(f"max_tasks must be a positive integer or None, got {max_tasks!r}")
        super().__init__(hassette, parent=parent)
        self._slots = asyncio.Semaphore(max_tasks) if max_tasks is not None else None
        self._tasks = set()
        self._sync_executor = sync_executor
        self._shutdown_stage_finished = False
        mark_ready(self, reason="TaskBucket initialized")

    @property
    def config_cancel_timeout(self) -> int | float:
        """Return the task cancellation timeout from the config."""
        return self.hassette.config.lifecycle.task_cancellation_timeout_seconds

    @property
    def config_log_level(self) -> LogLevel:
        """Return the log level from the config."""
        return self.hassette.config.logging.task_bucket

    @property
    def shutdown_stage_finished(self) -> bool:
        """Whether the owner's task-cancel shutdown stage has finished, so the owner counts as stopped."""
        return self._shutdown_stage_finished

    def mark_shutdown_stage_finished(self) -> None:
        """Record that the owner's task-cancel stage has finished; later arrivals follow ``add``. Idempotent."""
        self._shutdown_stage_finished = True

    def reset_for_restart(self) -> None:
        """Clear the stage-finished flag so the bucket admits work again.

        Called when the owner's next initialization attempt is accepted. Nothing is cancelled here: a task that
        arrived after the owner stopped was cancelled before it ran, and a task that refused to die already made
        the shutdown outcome restart-unsafe, so the attempt is never accepted while one is still running.
        """
        self._shutdown_stage_finished = False

    def pending_task_names(self) -> tuple[str, ...]:
        """Return a deterministic, synchronous snapshot of names for tasks still pending.

        Unlike :meth:`pending_tasks`, this returns plain, sorted names rather than task
        objects — safe to call from a force-terminal or timeout path that must inspect
        the bucket without awaiting anything.
        """
        return tuple(sorted(t.get_name() for t in self.pending_tasks()))

    def add(self, task: asyncio.Task[Any]) -> None:
        """Track ``task`` until it finishes.

        A task arriving after the owner's shutdown stage finished means some callback outlived its stopped
        owner. It is tracked, logged with a WARNING, and cancelled before its first step, so its body never runs
        and nothing is left running to overlap a restart (the task factory doesn't start tasks eagerly). A task
        that is already running when added gets a cancellation request.

        Failures aren't observed here; see the class docstring. Admission also records this bucket as the task's
        owner (``owning_bucket`` reads it), so a late arrival still names its bucket. A task added to a second
        bucket belongs to the last one.
        """
        setattr(task, _OWNER_ATTR, self)
        if self._shutdown_stage_finished:
            self.logger.warning(
                "[%s] task %s arrived after its owner stopped; cancelled before it runs",
                self.unique_name,
                task.get_name(),
            )
            task.cancel()
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def spawn(self, coro: CoroLikeT[T], *, name: str | None = None) -> asyncio.Task[T]:
        """Create and track a new task in this bucket, from the loop thread or any other thread."""
        # Assign once to a fixed-type local: a nested closure below captures the enclosing
        # scope's *declared* parameter type, not a narrowed one, so re-narrowing `name` after
        # this point would leave the closure seeing `str | None` again.
        task_name: str = name if name is not None else (getattr(coro, "__qualname__", None) or repr(coro))

        self.logger.debug("Spawning task %s in bucket %s", task_name, self.unique_name)
        current_thread = threading.get_ident()

        if current_thread == self.hassette.loop_thread_id:
            return self._create_spawned_task(coro, task_name)
        if self.hassette.config.dev_mode:
            self.logger.debug(
                "Cross-thread spawn: %s from thread %s (loop thread %s)",
                task_name,
                current_thread,
                self.hassette.loop_thread_id,
            )
        # Cross-thread: create the task on the real loop thread and wait for the handle
        task_future: Future[asyncio.Task[T]] = Future()

        def _create() -> None:
            try:
                task_future.set_result(self._create_spawned_task(coro, task_name))
            except Exception as exc:
                task_future.set_exception(exc)

        self.hassette.loop.call_soon_threadsafe(_create)
        try:
            return task_future.result(timeout=_CROSS_THREAD_SPAWN_TIMEOUT_SECONDS)
        except CfTimeoutError:
            # Accepted risk, not fixed: _create() is scheduled via call_soon_threadsafe()
            # and may still run on the loop thread after this timeout fires here on the
            # calling thread. If it does, the task is created and tracked by this bucket
            # (bounded, not leaked) even though the caller already saw this timeout and the
            # RuntimeError below. Closing the race would need a handshake between the two
            # threads; the trigger condition — an event loop frozen for the full timeout — is
            # itself a serious problem this bucket cannot mask, so the complexity is not
            # justified. See hassette issue #1811.
            self.logger.error(
                "Cross-thread spawn of '%s' timed out after %.0fs waiting for the event loop",
                task_name,
                _CROSS_THREAD_SPAWN_TIMEOUT_SECONDS,
            )
            raise RuntimeError(
                f"Cross-thread spawn of '{task_name}' timed out waiting for the event loop "
                "— the loop may have stopped or is severely congested"
            ) from None

    def _create_spawned_task(self, coro: CoroLikeT[T], name: str) -> asyncio.Task[T]:
        """Create the task for ``spawn()`` on the loop thread, gated on ``max_tasks`` when set."""
        if self._slots is None:
            with ctx.use_task_bucket(self):
                return asyncio.create_task(coro, name=name)

        try:
            with ctx.use_task_bucket(self):
                task = asyncio.create_task(_run_when_slot_free(self._slots, coro), name=name)
        except BaseException:
            _close_coro(coro)
            raise
        # A task cancelled before its first step, or while waiting for a slot, never starts
        # `coro`; closing it once the task is done avoids a "never awaited" warning. Closing a
        # coroutine that already ran to completion is a no-op.
        task.add_done_callback(lambda _: _close_coro(coro))
        return task

    def run_in_thread(self, fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> asyncio.Future[R]:
        """Run a synchronous function on the dedicated sync-handler executor.

        Delegates to :meth:`SyncExecutor.submit`, which handles context
        propagation, thread-handle tracking, and pool-saturation monitoring.

        Args:
            fn: The synchronous function to run.
            *args: Positional arguments to pass to the function.
            **kwargs: Keyword arguments to pass to the function.

        Returns:
            An :class:`asyncio.Future` that resolves to the return value of *fn*.
        """
        return self._sync_executor.submit(fn, *args, **kwargs)

    def post_to_loop(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """Schedule a callable on the event loop from any thread."""
        self.hassette.loop.call_soon_threadsafe(functools.partial(fn, *args, **kwargs))

    @overload
    def make_async_adapter(self, fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]: ...
    @overload
    def make_async_adapter(self, fn: Callable[P, R]) -> Callable[P, Awaitable[R]]: ...

    def make_async_adapter(self, fn: Callable[P, R] | Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        """Normalize a callable (sync or async) into an async callable with the same signature.

        - If `fn` is async: await it.
        - If `fn` is sync: run it in Hassette's thread pool executor via TaskBucket.run_in_thread.
        """
        if is_async_callable(fn):

            @functools.wraps(cast("Callable[..., object]", fn))
            async def _async_fn(*args: P.args, **kwargs: P.kwargs) -> R:
                return await cast("Callable[P, Awaitable[R]]", fn)(*args, **kwargs)

            return _async_fn

        @functools.wraps(cast("Callable[..., object]", fn))
        async def _sync_fn(*args: P.args, **kwargs: P.kwargs) -> R:
            return await self.run_in_thread(cast("Callable[P, R]", fn), *args, **kwargs)

        return _sync_fn

    def run_sync(
        self, fn: Coroutine[Any, Any, R], timeout_seconds: int | float | FalseySentinel | None = NOT_PROVIDED
    ) -> R:
        """Run a coroutine in a synchronous context.

        Args:
            fn: The coroutine to run (an awaited call's result, e.g. ``self.api.get_state(...)``, not the function).
            timeout_seconds: The timeout for the function call. Omit (or pass ``NOT_PROVIDED``)
                to use the config value; ``None`` blocks forever (no timeout — the same spelling
                ``concurrent.futures.Future.result()`` itself uses); ``0`` fails immediately; any
                other number is the timeout in seconds.

        Returns:
            The result of the function call.
        """
        if isinstance(timeout_seconds, FalseySentinel):
            # `isinstance`, not `is NOT_PROVIDED`: the parameter accepts any `FalseySentinel`
            # member, so an `is NOT_PROVIDED` check would leave `MISSING_VALUE`/`ANY_VALUE` in the
            # narrowed union. Treating every member as "not provided" also tolerates a sibling
            # sentinel passed here by mistake.
            timeout_seconds = self.hassette.config.lifecycle.run_sync_timeout_seconds

        # Name the wrapped coroutine (e.g. "Api.call_service") for error and log context; the
        # traceback shows the facade method that delegated here.
        label = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", repr(fn))

        # If we're already in an event loop, don't allow blocking calls.
        try:
            guard_not_in_event_loop(label)
        except RuntimeError:
            fn.close()  # close the coroutine to avoid warnings
            raise

        fut: Future[R] | None = None
        try:
            fut = asyncio.run_coroutine_threadsafe(fn, self.hassette.loop)
            return fut.result(timeout=timeout_seconds)
        finally:
            if fut is not None and not fut.done():
                fut.cancel()

    def run_callback_sync(
        self,
        fn: Callable[[], R],
        timeout_seconds: int | float | FalseySentinel | None = NOT_PROVIDED,
        *,
        capture_source: bool = True,
    ) -> R:
        """Call a synchronous, loop-affine function on the event loop from a worker thread, and return its result.

        The ``run_sync`` sibling for a plain callable, such as a registration method
        (``lambda: bus.on_state_change(...)``), in Home Assistant's ``run_callback_threadsafe`` shape. The call
        runs in the calling thread's context, so ``CURRENT_INVOCATION`` reaches it. The caller's registration
        source is captured here, on the calling thread, and passed in ``CALLER_REGISTRATION_SOURCE``: on the loop
        thread the stack no longer holds the caller's frames.

        Args:
            fn: The zero-argument callable to run on the loop.
            timeout_seconds: As for ``run_sync``. A call the loop hasn't started when the timeout expires is
                withdrawn and never runs; one it has started runs to completion, since it can't be interrupted.
            capture_source: Capture the caller's registration source. ``False`` for calls that register nothing
                (removals), which skips the stack walk.

        Returns:
            The callable's return value.
        """
        if isinstance(timeout_seconds, FalseySentinel):
            timeout_seconds = self.hassette.config.lifecycle.run_sync_timeout_seconds
        # Name the method the user called (the facade method, or a removal), not the lambda it passes.
        guard_not_in_event_loop(sys._getframe(1).f_code.co_qualname)

        fut: Future[R] = Future()

        def call() -> None:
            if not fut.set_running_or_notify_cancel():
                return
            try:
                fut.set_result(fn())
            except Exception as exc:  # broad: delivered to the waiting thread, which re-raises it
                fut.set_exception(exc)
            except BaseException as exc:
                # Also ends the loop's callback (KeyboardInterrupt, SystemExit), but the thread mustn't wait out its
                # timeout for a result that will never come.
                fut.set_exception(exc)
                raise

        token = CALLER_REGISTRATION_SOURCE.set(capture_registration_source() if capture_source else None)
        try:
            self.hassette.loop.call_soon_threadsafe(call)
        finally:
            CALLER_REGISTRATION_SOURCE.reset(token)
        try:
            return fut.result(timeout=timeout_seconds)
        finally:
            # Withdraws a call the loop hasn't started (see set_running_or_notify_cancel); a no-op otherwise.
            fut.cancel()

    def require_loop_thread(self, what: str, via: str) -> None:
        """Raise unless the caller is on the event loop's thread (or no loop thread is recorded yet).

        Registration and lifecycle calls mutate loop-owned state, so a call from a worker thread must go through
        something that hops onto the loop.

        Args:
            what: What was called, such as ``Bus registration``.
            via: What the error says to call it through instead, such as ``self.bus.sync``.

        Raises:
            RuntimeError: The caller is on another thread.
        """
        if not self.in_loop_thread():
            raise RuntimeError(
                f"{what} was called off the event loop thread. "
                f"From a sync handler or another thread, call it through {via} instead."
            )

    def in_loop_thread(self) -> bool:
        """Whether the caller is on the event loop's thread, or no loop thread is recorded yet.

        Before the loop starts there is no thread to hop to, so callers run inline then.
        """
        loop_thread_id = self.hassette.loop_thread_id
        return loop_thread_id is None or threading.get_ident() == loop_thread_id

    async def run_on_loop_thread(self, fn: Callable[..., R], *args: Any, **kwargs: Any) -> R:
        """Run a synchronous function on the main event loop thread.

        This is useful for ensuring that loop-affine code runs in the correct context.
        """
        fut = self.hassette.loop.create_future()

        def _call() -> None:
            try:
                fut.set_result(fn(*args, **kwargs))
            except Exception as exc:
                fut.set_exception(exc)

        self.hassette.loop.call_soon_threadsafe(_call)
        return await fut

    def create_task_on_loop(self, coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]:
        """Create a task on the main event loop thread, in this bucket's context."""
        with ctx.use_task_bucket(self):
            return self.hassette.loop.create_task(coro, name=name)

    def pending_tasks(self) -> list[asyncio.Task[Any]]:
        """Return a snapshot list of non-completed tasks in this bucket.

        This is the recommended public accessor for drain helpers and test
        infrastructure. Returns a fresh list so callers can safely iterate after
        mutations to the internal set without risking a ``RuntimeError``.

        Returns:
            A list of tasks that are currently running (not yet done).
        """
        return [t for t in list(self._tasks) if not t.done()]

    def tracks(self, task: asyncio.Task[Any]) -> bool:
        """Whether ``task`` is unfinished and in this bucket, so cancelling the bucket's tasks would cancel it."""
        return task in self._tasks

    def cancellable_tasks(self) -> list[asyncio.Task[Any]]:
        """Return a snapshot of pending tasks, excluding the task calling this method.

        Returns:
            The tasks from :meth:`pending_tasks` other than ``asyncio.current_task()``.
        """
        current = asyncio.current_task()
        return [t for t in self.pending_tasks() if t is not current]

    def cancel_all_sync(self) -> None:
        """Cancel all tracked tasks without awaiting completion (fire-and-forget)."""
        for t in self.cancellable_tasks():
            t.cancel()

    async def cancel_all(self, *, timeout: float | None = None) -> tuple[str, ...]:
        """Cancel all tracked tasks, wait for them to finish, and return names still pending.

        Args:
            timeout: Seconds to wait for tasks to finish after cancellation. Defaults to
                ``task_cancellation_timeout_seconds`` from config.

        Returns:
            A sorted tuple of the names of tasks that were still pending after the bounded
            wait. Duplicate names are not removed. Empty if every tracked task finished, or
            if there was nothing to cancel.
        """
        tasks = self.cancellable_tasks()

        if not tasks:
            self.logger.debug("No tasks to cancel in bucket %s", self.unique_name)
            return ()

        effective_timeout = timeout if timeout is not None else self.config_cancel_timeout
        self.logger.debug("Cancelling %d tasks in bucket %s", len(tasks), self.unique_name)
        cancel_start = asyncio.get_running_loop().time()
        for t in tasks:
            t.cancel()

        done, pending = await asyncio.wait(tasks, timeout=effective_timeout)
        self.logger.debug(
            "%d tasks done, %d still pending in bucket %s — completed in %.2fs",
            len(done),
            len(pending),
            self.unique_name,
            elapsed_since(cancel_start),
        )

        for t in pending:
            self.logger.warning(
                "[%s] task %s refused to die within %.2fs", self.unique_name, t.get_name(), effective_timeout
            )

        return tuple(sorted(t.get_name() for t in pending))

    def __bool__(self) -> bool:
        # Always truthy: "if bucket:" means "a bucket exists", never "it has tasks" (make_task_factory relies on this).
        return True

    def __len__(self) -> int:
        return len(self._tasks)


async def _run_when_slot_free[T](slots: asyncio.Semaphore, coro: CoroLikeT[T]) -> T:
    """Run ``coro`` once ``slots`` has a free slot, releasing the slot when ``coro`` finishes."""
    await slots.acquire()
    try:
        return await coro
    finally:
        slots.release()


def _close_coro(coro: CoroLikeT[Any]) -> None:
    """Close ``coro`` if it supports ``close()``, so it never warns that it was never awaited."""
    close = getattr(coro, "close", None)
    if callable(close):
        close()


TaskFactoryT = Callable[..., "asyncio.Future[Any]"]
ExceptionHandlerT = Callable[[asyncio.AbstractEventLoop, dict[str, Any]], object]


def make_task_factory(previous: TaskFactoryT | None) -> Callable[..., "asyncio.Future[Any]"]:
    """Build an event-loop task factory that tracks each task whose context names a task bucket.

    The factory names no ``Hassette``: a task whose context has ``CURRENT_BUCKET`` set is built as a plain
    ``asyncio.Task`` and admitted to that bucket; every other task is built by ``previous`` (the factory installed
    before this one), or as a plain ``asyncio.Task`` when there was none, and no bucket tracks it. Hassette's own
    work always runs in a bucket context (lifecycle hooks under ``use_task_bucket``, ``spawn()``), so the tasks
    left untracked are ones Hassette didn't start: pytest's, an embedder's, a library's.

    Args:
        previous: The loop's task factory before this one was installed, or ``None``.

    Returns:
        A factory for ``loop.set_task_factory()``, carrying the marker ``install_loop_hooks()`` checks.
    """

    def factory(loop: asyncio.AbstractEventLoop, coro: CoroLikeT, **kwargs: Any) -> "asyncio.Future[Any]":
        """Admit the task to its context's bucket, or hand it to the previous factory.

        Python 3.14 changed create_task() to forward **kwargs (including ``name``)
        to the task factory. We pop ``name`` and apply it after construction so the
        auto-naming fallback still works for callers that don't pass one.
        """
        # `is not None`, not truthiness: a bucket's truthiness must not call `__len__`
        current_bucket = ctx.CURRENT_BUCKET.get()
        if current_bucket is None:
            if previous is not None:
                return previous(loop, coro, **kwargs)  # kwargs-forward-ok: asyncio's task-factory convention
            return asyncio.Task(coro, loop=loop, **kwargs)  # kwargs-forward-ok: asyncio's task-factory convention
        explicit_name = kwargs.pop("name", None)
        # kwargs is whatever asyncio's event loop decides to pass a task factory -- a stdlib
        # calling convention this code doesn't control.
        # Pass loop=loop explicitly: this factory can run from foreign-thread contexts (e.g. anyio's
        # to_thread.run_sync) where there is no running loop to infer.
        task: asyncio.Task[Any] = asyncio.Task(coro, loop=loop, **kwargs)  # kwargs-forward-ok: see comment above
        if explicit_name is not None:
            task.set_name(explicit_name)
        elif not task.get_name() or task.get_name().startswith(_ASYNCIO_DEFAULT_TASK_NAME_PREFIX):
            # getattr fallback avoids AttributeError on some coroutines/generators
            name = getattr(coro, "__name__", type(coro).__name__)
            task.set_name(name)
        current_bucket.add(task)
        return task

    setattr(factory, _HOOKS_MARKER_ATTR, True)
    return factory


def bucket_owner(bucket: TaskBucket) -> Resource:
    """The resource that owns ``bucket``: its parent, or its ``Hassette`` for a bucket with none."""
    return bucket.parent if bucket.parent is not None else bucket.hassette


def owning_bucket(task: asyncio.Task[Any]) -> TaskBucket | None:
    """The bucket that owns ``task``: the one that admitted it, else the one current in its context, else ``None``.

    ``TaskBucket.add`` records the owner as an attribute on the task. It is an attribute, not a weak mapping,
    because the handler can run for a task collected through a reference cycle, when a weak entry is already
    gone. Only a task no bucket admitted (a lifecycle task, one made on a foreign thread) falls back to the bucket
    in its own context. An explicit ``create_task(context=...)`` makes the context disagree with the admitting
    bucket, which is why admission decides.
    """
    admitted = getattr(task, _OWNER_ATTR, None)
    if admitted is not None:
        return admitted
    return task.get_context().get(ctx.CURRENT_BUCKET)


def make_exception_handler(
    previous: ExceptionHandlerT | None,
) -> Callable[[asyncio.AbstractEventLoop, dict[str, Any]], None]:
    """Build a loop exception handler that reports unretrieved bucket-task failures through the failure channel.

    asyncio calls a loop's exception handler for a task whose exception nobody retrieved, when the task is
    garbage-collected (0-2 loop turns after it ends, unless something still references it). That is the
    only failure criterion for bucket tasks: an exception an awaiter retrieved was handled.

    Args:
        previous: The handler this one replaces, or ``None`` for asyncio's default.

    Returns:
        A handler for ``loop.set_exception_handler()``. A task failure whose task has an owning bucket is reported
        to that bucket's ``Hassette`` with the bucket's owner; every other context (a task no bucket owns, a
        non-task error) goes to ``previous``, or to ``loop.default_exception_handler`` when there was none.
    """

    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        task = context.get("future")
        exc = context.get("exception")
        if isinstance(task, asyncio.Task) and isinstance(exc, BaseException):
            bucket = owning_bucket(task)
            if bucket is not None:
                note = f"task {task.get_name()!r} in {bucket.unique_name} ended with an exception nobody retrieved"
                bucket.hassette.report_failure(bucket_owner(bucket), exc, note=note)
                return
        if previous is not None:
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    setattr(handler, _HOOKS_MARKER_ATTR, True)
    return handler


def install_loop_hooks(loop: asyncio.AbstractEventLoop) -> None:
    """Install the bucket-tracking task factory and exception handler on ``loop``, once.

    Each hook wraps the one installed before it. Neither names a ``Hassette``, so they are never removed: a later
    root on the same loop finds them in place, and a loop that outlives every root keeps calling the hooks it had
    before. A loop whose hooks already carry the marker is left alone, so the hooks never wrap themselves.
    """
    factory = loop.get_task_factory()
    if not getattr(factory, _HOOKS_MARKER_ATTR, False):
        loop.set_task_factory(make_task_factory(factory))  # pyright: ignore[reportArgumentType]
    handler = loop.get_exception_handler()
    if not getattr(handler, _HOOKS_MARKER_ATTR, False):
        loop.set_exception_handler(make_exception_handler(handler))


def _create_task_bucket(hassette: "Hassette", owner: Resource) -> TaskBucket:
    return TaskBucket(hassette, parent=owner, sync_executor=hassette.sync_executor)


# Import-time registration: Resource.__init__ builds its default bucket through this factory, so it can avoid importing
# TaskBucket (see register_task_bucket_factory).
register_task_bucket_factory(_create_task_bucket)
