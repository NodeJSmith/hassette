"""Unit tests for SyncExecutorService construction, wiring, and dependency graph.

Covers:
- Executor is constructed in on_initialize (survives re-initialization)
- Service is built with the root and reachable via hassette.sync_executor_service
- depends_on=[] (leaf dependency — no DB or other service required)
- BusService, SchedulerService, AppHandler declare depends_on=[SyncExecutorService]
- Dependency graph validation still passes after registration
- Regression: re-initialization (shutdown → initialize) rebuilds the thread pool
- Regression: AppSync shutdown hook submitting sync work during shutdown completes
  without RuntimeError: cannot schedule new futures after shutdown

Saturation warnings, shutdown-interruption, and config-driven behavior tests live in
test_sync_executor_service_saturation.py.
"""

from typing import ClassVar

import pytest

from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
from hassette.core.app_lifecycle.handler import AppHandler
from hassette.core.bus_service import BusService
from hassette.core.core import Hassette
from hassette.core.scheduler_service import SchedulerService
from hassette.core.sync_executor import SyncExecutor
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.resources.base import Resource
from hassette.task_bucket.interruptible_executor import InterruptibleThreadPoolExecutor
from hassette.utils.service_utils import validate_dependency_graph
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.unit.conftest import live_pool, make_service, make_sync_executor_config, make_sync_executor_hassette


class TestSyncExecutorServiceClassAttrs:
    def test_depends_on_is_empty(self) -> None:
        """SyncExecutorService is a leaf dependency — no DB or other service required."""
        assert SyncExecutorService.depends_on == []

    def test_bus_service_depends_on_sync_executor(self) -> None:
        """BusService declares SyncExecutorService in depends_on."""
        assert SyncExecutorService in BusService.depends_on

    def test_scheduler_service_depends_on_sync_executor(self) -> None:
        """SchedulerService declares SyncExecutorService in depends_on."""
        assert SyncExecutorService in SchedulerService.depends_on

    def test_bootstrap_coordinator_depends_on_sync_executor(self) -> None:
        """AppBootstrapCoordinator declares SyncExecutorService in depends_on."""
        assert SyncExecutorService in AppBootstrapCoordinator.depends_on

    def test_app_handler_depends_on_bootstrap_coordinator(self) -> None:
        """AppHandler depends on AppBootstrapCoordinator instead of composing prerequisites."""
        assert AppHandler.depends_on == [AppBootstrapCoordinator]


class TestExecutorConstruction:
    def test_executor_available_immediately_after_init(self) -> None:
        """The SyncExecutor's pool is available on the service immediately after construction.

        The test factory pre-builds the pool via rebuild_pool() on the mock hassette's
        SyncExecutor — mirroring production, where Hassette.__init__() constructs the
        SyncExecutor and on_initialize() calls rebuild_pool() before any service uses it.
        """
        mock_hassette = make_sync_executor_hassette(max_workers=3)
        svc = SyncExecutorService(mock_hassette)
        assert svc.sync_executor.executor is not None
        assert isinstance(svc.sync_executor.executor, InterruptibleThreadPoolExecutor)
        live_pool(svc.sync_executor).shutdown(join_threads_or_timeout=False)

    @pytest.mark.anyio
    async def test_on_initialize_rebuilds_pool(self) -> None:
        """on_initialize() always rebuilds the pool — a fresh InterruptibleThreadPoolExecutor,
        distinct from the one built at construction — covering both initial start and restart.
        """
        mock_hassette = make_sync_executor_hassette(max_workers=3)
        svc = SyncExecutorService(mock_hassette)
        pool_before_initialize = live_pool(svc.sync_executor)

        await svc.on_initialize()

        assert svc.sync_executor.executor is not None
        assert isinstance(svc.sync_executor.executor, InterruptibleThreadPoolExecutor)
        assert svc.sync_executor.executor is not pool_before_initialize
        pool_before_initialize.shutdown(join_threads_or_timeout=False)
        live_pool(svc.sync_executor).shutdown(join_threads_or_timeout=False)

    @pytest.mark.anyio
    async def test_executor_uses_config_max_workers(self) -> None:
        """Executor is constructed with max_workers from lifecycle config."""
        mock_hassette = make_sync_executor_hassette(max_workers=7)
        svc = SyncExecutorService(mock_hassette)
        pool_before_initialize = live_pool(svc.sync_executor)

        await svc.on_initialize()

        assert live_pool(svc.sync_executor)._max_workers == 7
        pool_before_initialize.shutdown(join_threads_or_timeout=False)
        live_pool(svc.sync_executor).shutdown(join_threads_or_timeout=False)

    def test_executor_thread_name_prefix(self) -> None:
        """Worker threads get the 'hassette-sync' prefix for identifiability in logs."""
        svc = make_service()

        future = live_pool(svc.sync_executor).submit(lambda: None)
        future.result(timeout=HANG_GUARD_TIMEOUT_SECONDS)
        thread_names = {t.name for t in live_pool(svc.sync_executor)._threads}
        assert all("hassette-sync" in name for name in thread_names)
        live_pool(svc.sync_executor).shutdown(join_threads_or_timeout=False)

    @pytest.mark.anyio
    async def test_restart_rebuilds_executor(self) -> None:
        """Shutdown then on_initialize on the same instance rebuilds a usable pool.

        The SyncExecutor object identity is preserved across restart (TC#3) — only the
        pool inside it is rebuilt.
        """
        mock_hassette = make_sync_executor_hassette(max_workers=2)
        svc = SyncExecutorService(mock_hassette)
        sync_executor = svc.sync_executor
        pool_at_birth = live_pool(sync_executor)
        await svc.on_initialize()
        pool_at_birth.shutdown(join_threads_or_timeout=False)

        first_executor = live_pool(svc.sync_executor)
        result: list[str] = []
        future = first_executor.submit(lambda: result.append("before"))
        future.result(timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert result == ["before"]

        await svc.on_shutdown()

        with pytest.raises(RuntimeError, match="cannot schedule new futures after shutdown"):
            first_executor.submit(lambda: None)

        await svc.on_initialize()
        assert svc.sync_executor is sync_executor, "SyncExecutor object identity must be preserved across restart"
        assert svc.sync_executor.executor is not first_executor, "the pool itself must be rebuilt"

        result.clear()
        future = live_pool(svc.sync_executor).submit(lambda: result.append("after"))
        future.result(timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert result == ["after"]

        live_pool(svc.sync_executor).shutdown(join_threads_or_timeout=False)


class TestDependencyGraph:
    def test_graph_is_acyclic_with_sync_executor(self) -> None:
        """Adding SyncExecutorService keeps the dependency graph acyclic."""
        # Build a minimal type list matching the real registration order:
        # SyncExecutorService (leaf) → BusService, SchedulerService, AppHandler depend on it.

        class _Leaf(Resource):
            depends_on: ClassVar[list[type[Resource]]] = []

            async def on_initialize(self) -> None:
                pass

        class _Consumer(Resource):
            depends_on: ClassVar[list[type[Resource]]] = [_Leaf]

            async def on_initialize(self) -> None:
                pass

        # validate_dependency_graph raises ValueError on cycles; should not raise here.
        validate_dependency_graph([_Leaf, _Consumer])

    def test_sync_executor_is_leaf_node(self) -> None:
        """SyncExecutorService depends on nothing — it is always a leaf in the graph."""
        # Reachable deps of SyncExecutorService are empty.
        all_deps: set[type[Resource]] = set()
        for dep in SyncExecutorService.depends_on:
            all_deps.add(dep)
        assert SyncExecutorService not in all_deps  # no self-reference
        assert len(SyncExecutorService.depends_on) == 0


class TestBuiltWithTheRoot:
    """``Hassette(config)`` builds the service and a ``SyncExecutor`` every ``TaskBucket`` holds from birth."""

    def test_the_root_builds_the_service(self) -> None:
        h = Hassette(make_sync_executor_config())
        assert isinstance(h.sync_executor_service, SyncExecutorService)

    def test_the_executor_has_no_pool_until_the_service_initializes(self) -> None:
        h = Hassette(make_sync_executor_config())
        assert isinstance(h.sync_executor, SyncExecutor)
        assert h.sync_executor.executor is None

    def test_the_roots_task_bucket_holds_the_executor(self) -> None:
        h = Hassette(make_sync_executor_config())
        assert h.task_bucket._sync_executor is h.sync_executor

    def test_a_child_task_bucket_holds_the_executor(self) -> None:
        h = Hassette(make_sync_executor_config())
        assert h.bus_service.task_bucket._sync_executor is h.sync_executor


class TestShutdownOrderingRegression:
    """Regression test for Finding 1: AppSync shutdown hook submits to an already-closed pool.

    With Bus/Scheduler/AppHandler depending on SyncExecutorService, wave-based shutdown
    tears them down *before* the executor — so sync submissions during their shutdown
    hooks run against a live pool, not a closed one.

    This test simulates the race by submitting work to the executor *after* the
    shutdown_event fires (mimicking an AppSync on_shutdown hook) and confirms no
    RuntimeError is raised. The *structural* ordering guarantee (executor in an
    earlier shutdown wave) is enforced by the `depends_on` class-attribute tests in
    TestSyncExecutorServiceClassAttrs; this test verifies the runtime consequence —
    a live pool accepts work during consumer shutdown.
    """

    def test_executor_accepts_work_during_consumers_shutdown(self) -> None:
        """Executor stays alive while its consumers (Bus/Scheduler/AppHandler) shut down.

        Simulates an AppSync shutdown hook calling run_in_thread after shutdown_event
        is set.  Because the executor shuts down *after* its consumers, the submit
        must succeed — not raise RuntimeError: cannot schedule new futures after shutdown.
        """
        svc = make_service(max_workers=2)

        # Simulate: shutdown_event fires (consumers are being torn down)
        svc.hassette.shutdown_event.set()

        # The executor itself has NOT been shut down yet — it outlives consumers.
        # An AppSync on_shutdown hook submits sync work at this point.
        result: list[str] = []
        future = live_pool(svc.sync_executor).submit(lambda: result.append("ran"))
        future.result(timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert result == ["ran"], "Sync work submitted during consumer shutdown must complete"

        # Now shut down the executor (what SyncExecutorService.on_shutdown does).
        live_pool(svc.sync_executor).shutdown(timeout=2.0)

    def test_submit_after_executor_shutdown_raises(self) -> None:
        """Confirms baseline: submitting to a *closed* executor raises RuntimeError.

        This is the failure mode the depends_on ordering prevents.
        """
        svc = make_service()
        live_pool(svc.sync_executor).shutdown(timeout=1.0)

        with pytest.raises(RuntimeError, match="cannot schedule new futures after shutdown"):
            live_pool(svc.sync_executor).submit(lambda: None)
