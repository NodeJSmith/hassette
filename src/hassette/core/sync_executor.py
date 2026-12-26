"""SyncExecutor — plain capability class owning the dedicated thread pool for sync user code.

This module owns the InterruptibleThreadPoolExecutor used by TaskBucket.run_in_thread for
all sync user code (handlers, jobs, App sync lifecycle hooks). Framework-internal
asyncio.to_thread calls (logging, database) are NOT routed here — they continue using
the loop-default executor.

SyncExecutor is a plain class (no Resource/Service base), following the Router
(hassette.bus.router) and AppRegistry (hassette.core.app_lifecycle.registry) precedent — it is
constructed during Hassette.__init__() before the Resource lifecycle starts, so every
TaskBucket holds a SyncExecutor reference from birth. The pool is not created at
construction — rebuild_pool() is the sole pool constructor, called by
SyncExecutorService.on_initialize() on both first start and re-initialization.

SyncExecutorService (hassette.core.sync_executor_service) wraps this capability for
lifecycle concerns: on_initialize() creates the pool via rebuild_pool(), serve() runs
the saturation probe loop, and on_shutdown() tears the pool down via shutdown_pool().
"""

import asyncio
import threading
from contextlib import suppress
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from logging import getLogger
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from hassette.config.models import LifecycleConfig
from hassette.task_bucket.interruptible_executor import InterruptibleThreadPoolExecutor
from hassette.utils.warn_pacer import WarnPacer

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future

P = ParamSpec("P")
R = TypeVar("R")

# Pool saturation defaults, read from LifecycleConfig so the config model is their only owner.
# Pool saturation is a global condition (not per-entity), so a single global timestamp is the right
# rate-limit model (cf. execution_pipeline.enqueue_record). Users configure them via
# lifecycle.sync_executor_saturation_warn_threshold / lifecycle.sync_executor_saturation_warn_rate_limit_seconds;
# these module-level copies exist only so SyncExecutor works standalone (e.g. in tests) without a
# HassetteConfig, and are what rebuild_pool() falls back to when the caller omits them.
_DEFAULT_SATURATION_WARN_THRESHOLD: float = LifecycleConfig.model_fields[
    "sync_executor_saturation_warn_threshold"
].default
DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS: float = LifecycleConfig.model_fields[
    "sync_executor_saturation_warn_rate_limit_seconds"
].default

# Probe cadence — how often serve() reads pool occupancy when there are no new submissions.
# This is the "8/8 workers stuck" detection signal: a submission-only check goes silent
# exactly when the pool is fully starved, so the probe fires regardless of submission rate.
# Fixed (not user-configurable): keeping it >= the *default* rate-limit window prevents
# self-suppression at default settings. Raising the configured rate-limit window above this
# probe interval doesn't silence the probe — it just aligns probe-triggered warnings to the
# rate-limit cadence instead of the probe cadence.
SATURATION_PROBE_INTERVAL_SECONDS = 30.0

# Worker thread name prefix for the dedicated sync-user-code pool. Shared with the test
# mock executor so pool-identity assertions match production threads.
SYNC_EXECUTOR_THREAD_NAME_PREFIX = "hassette-sync"


@dataclass
class SyncWorkerHandle:
    """Shared handle between the loop thread and a sync worker for thread-identity tracking.

    Created by ``submit()`` on the loop thread and stored in ``SYNC_WORKER_HANDLE``.
    The worker thread sets ``handle.thread`` and ``handle.active`` via closure;
    ``_execute`` in ``command_executor`` reads both at the timeout site — ``active``
    distinguishes a genuinely leaked thread from a pool thread that finished the
    submitted fn but remains alive between jobs.
    """

    thread: threading.Thread | None = None
    active: bool = False
    """True while ``fn`` is executing on the worker thread; False before and after."""


SYNC_WORKER_HANDLE: ContextVar[SyncWorkerHandle | None] = ContextVar("sync_worker_handle", default=None)
"""Carries the worker handle for the current sync submission from the loop thread to _execute.

Set on the loop thread in ``submit()`` immediately after creating the handle.
``_execute`` (same asyncio task, same context snapshot) reads this ContextVar to check
``handle.thread.is_alive()`` at the timeout site.

The worker accesses the handle via closure, not via this ContextVar.  The ContextVar exists so
that ``_execute`` (running on the loop thread, in the same asyncio task) can read back the
handle reference.
"""


class SyncExecutor:
    """Plain capability class that owns the dedicated thread-pool executor for sync user code.

    Follows the Router (``hassette.bus.router``) / AppRegistry (``hassette.core.app_lifecycle.registry``)
    pattern — no ``Resource``/``Service`` base class, no ``hassette`` parameter, no lifecycle
    hooks. This is what makes it constructable during ``Hassette.__init__()`` before the
    Resource lifecycle starts, so every ``TaskBucket`` holds a ``SyncExecutor`` reference from birth.

    The pool is not created at construction — ``rebuild_pool()`` is the sole pool constructor,
    called by ``SyncExecutorService.on_initialize()`` on both first start and re-initialization;
    until then ``submit()`` raises. ``shutdown_pool()`` tears the pool down within a budgeted
    timeout.
    """

    executor: InterruptibleThreadPoolExecutor | None
    """The dedicated thread-pool executor for all sync user code. None until rebuild_pool()."""

    max_workers: int
    """Worker-thread limit of the current pool. 0 until rebuild_pool() sets it, sourced from
    lifecycle.sync_executor_max_workers."""

    _outstanding_submissions: int
    """Count of queued jobs plus busy workers, including workers whose caller already timed out
    (loop-thread-only, no lock needed)."""

    saturation_warn_pacer: WarnPacer
    """Paces the pool-saturation WARNING; reset by ``rebuild_pool()``."""

    saturation_warn_threshold: float
    """Occupancy fraction (0-1) above which log_saturation_rate_limited() warns.
    Set by rebuild_pool(), sourced from lifecycle.sync_executor_saturation_warn_threshold."""

    saturation_warn_rate_limit_seconds: float
    """Minimum seconds between repeated saturation WARNINGs. Set by rebuild_pool(), sourced
    from lifecycle.sync_executor_saturation_warn_rate_limit_seconds."""

    def __init__(self) -> None:
        self.executor = None
        self.max_workers = 0
        self._outstanding_submissions = 0
        self.saturation_warn_pacer = WarnPacer()
        self.saturation_warn_threshold = _DEFAULT_SATURATION_WARN_THRESHOLD
        self.saturation_warn_rate_limit_seconds = DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS
        self.logger = getLogger(f"{__name__}.SyncExecutor")

    def rebuild_pool(
        self,
        max_workers: int,
        thread_name_prefix: str = SYNC_EXECUTOR_THREAD_NAME_PREFIX,
        saturation_warn_threshold: float = _DEFAULT_SATURATION_WARN_THRESHOLD,
        saturation_warn_rate_limit_seconds: float = DEFAULT_SATURATION_WARN_RATE_LIMIT_SECONDS,
    ) -> None:
        """Create a fresh thread pool and reset saturation state.

        Sole pool constructor — called by ``SyncExecutorService.on_initialize()`` on both
        first start and re-initialization. Does not shut down any existing pool; the caller
        always calls ``shutdown_pool()`` before re-initializing on restart.

        Args:
            max_workers: Maximum number of worker threads for the new pool.
            thread_name_prefix: Prefix applied to spawned worker thread names.
            saturation_warn_threshold: Occupancy fraction (0-1) above which a saturation
                WARNING is logged. Defaults to lifecycle.sync_executor_saturation_warn_threshold's
                default value.
            saturation_warn_rate_limit_seconds: Minimum seconds between repeated saturation
                WARNINGs. Defaults to lifecycle.sync_executor_saturation_warn_rate_limit_seconds's
                default value.
        """
        self.executor = InterruptibleThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self.max_workers = max_workers
        self._outstanding_submissions = 0
        self.saturation_warn_pacer = WarnPacer()
        self.saturation_warn_threshold = saturation_warn_threshold
        self.saturation_warn_rate_limit_seconds = saturation_warn_rate_limit_seconds

    def shutdown_pool(self, timeout: float) -> None:
        """Shut down the thread pool within the given join/interrupt budget.

        Args:
            timeout: Total seconds budgeted for the join/interrupt loop.
        """
        if self.executor is not None:
            self.executor.shutdown(timeout=timeout)

    def surviving_threads(self) -> list[str]:
        """Names of pool worker threads still alive, read after ``shutdown_pool()``.

        A thread blocked in C code can survive the join-or-interrupt budget; the root reports any
        that did, since they would otherwise hold the process at interpreter exit.
        """
        if self.executor is None:
            return []
        return self.executor.surviving_threads()

    def submit(self, fn: "Callable[P, R]", *args: "P.args", **kwargs: "P.kwargs") -> "asyncio.Future[R]":
        """Submit a sync function to the dedicated executor with context propagation.

        Captures the calling thread's contextvars, wraps them into the worker call,
        and tracks the submission for pool-saturation monitoring.

        Args:
            fn: The synchronous function to run.
            *args: Positional arguments to pass to the function.
            **kwargs: Keyword arguments to pass to the function.

        Returns:
            An :class:`asyncio.Future` that resolves to the return value of *fn*.

        Raises:
            RuntimeError: If the pool has not been created via ``rebuild_pool()``.
        """
        if self.executor is None:
            raise RuntimeError("SyncExecutor.submit() called before rebuild_pool() — no pool available")
        parent_ctx = copy_context()
        handle = SyncWorkerHandle()
        SYNC_WORKER_HANDLE.set(handle)

        def _call() -> R:
            handle.thread = threading.current_thread()
            handle.active = True
            try:
                return parent_ctx.run(fn, *args, **kwargs)
            finally:
                handle.active = False

        loop = asyncio.get_running_loop()
        pool_future = self.executor.submit(_call)
        self.track_submission(pool_future)
        return asyncio.wrap_future(pool_future, loop=loop)

    def track_submission(self, pool_future: "Future[Any]") -> None:
        """Track an outstanding submission until the job finishes or is cancelled while queued.

        Takes the concurrent future rather than the asyncio one: an execution timeout cancels the
        asyncio future at once, while the worker thread stays busy until the blocking call returns.

        Must be called on the event loop thread. The increment runs there directly and the
        decrement is scheduled back onto it, so no lock is needed.

        Args:
            pool_future: The future returned by the pool's ``submit()``.
        """
        loop = asyncio.get_running_loop()
        pool = self.executor

        def release() -> None:
            # A worker abandoned at shutdown can finish after rebuild_pool() has reset the count
            # for a new pool, which its job was never part of.
            if self.executor is pool:
                self._outstanding_submissions = max(0, self._outstanding_submissions - 1)

        def on_worker_done(_pool_future: "Future[Any]") -> None:
            # Usually runs on the worker thread, possibly after the loop has closed at shutdown,
            # when there is no count left to maintain.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(release)

        self._outstanding_submissions += 1
        pool_future.add_done_callback(on_worker_done)
        self.log_saturation_rate_limited()

    def log_saturation_rate_limited(self) -> None:
        """Emit a rate-limited pool-saturation WARNING when outstanding submissions cross the threshold."""
        if self.executor is None:
            return

        occupancy = self._outstanding_submissions / self.max_workers
        if occupancy < self.saturation_warn_threshold:
            return

        if not self.saturation_warn_pacer.allow(self.saturation_warn_rate_limit_seconds):
            return

        # _work_queue is a SimpleQueue; qsize() is accurate under the GIL.
        queue_depth: int = self.executor._work_queue.qsize()  # pyright: ignore[reportAttributeAccessIssue]

        self.logger.warning(
            "Sync-handler pool approaching saturation: ~%d/%d outstanding submissions, %d queued "
            "— consider raising lifecycle.sync_executor_max_workers or async-ifying slow handlers",
            self._outstanding_submissions,
            self.max_workers,
            queue_depth,
        )
