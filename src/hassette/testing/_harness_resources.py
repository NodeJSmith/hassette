"""Resource subclasses the test harness runs in place of their production counterparts."""

from collections.abc import Coroutine
from typing import Any, TypeVar

from hassette.core.core import Hassette
from hassette.core.event_stream_service import EventStreamService
from hassette.core.integration_service import IntegrationService
from hassette.core.integration_store import InstanceKey, StoredRow
from hassette.core.state_proxy import StateProxy
from hassette.integration.declarations import Declaration, EntityState
from hassette.resources.base import Resource
from hassette.resources.service import Service

T = TypeVar("T")


class HarnessHassette(Hassette):
    """Thin Hassette subclass for use in the test harness.

    Overrides these methods to make the harness lifecycle work:
    - should_skip_dependency_check: prevents startup from blocking on unmet deps.
    - wait_for_ready: returns True immediately so services do not deadlock during
      harness-controlled startup.
    - report_service_failure: reports the failure without routing it, so a required service failing in a
      shared harness never latches a fatal reason or requests shutdown for the tests that follow.
    """

    def should_skip_dependency_check(self) -> bool:
        return True

    async def wait_for_ready(self, resources: list[Resource] | Resource, timeout: float | None = None) -> bool:
        """Immediately return True (no-op stub).

        In the test harness, services call ``self.hassette.wait_for_ready()``
        during ``on_initialize()``.  The harness controls the lifecycle
        explicitly (``HassetteHarness.start()`` waits on real children via
        the utility function), so dependency waits inside individual services
        must be no-ops — allowing them to block would deadlock the startup
        sequence.

        Note: This no-op stub is NOT the right tool for testing startup
        races (e.g., "what happens when a dependency is not yet ready?").
        For startup race tests, use ``asyncio.Event`` as a gate and inject a
        custom ``wait_for_ready`` side-effect. See
        ``.claude/rules/regression-test-patterns.md`` for the recommended pattern using
        ``AsyncMock(side_effect=lambda _: gate.wait())``.
        """
        return True

    def report_service_failure(self, service: Service, exc: BaseException) -> None:
        """Report the failure without routing it: no fatal latch, no shutdown request.

        The serve wrapper's report reaches the log and ``failure_sink`` only through here, so this must still
        report; only the routing is skipped.
        """
        self.report_failure(service, exc)


class HarnessStateProxy(StateProxy):
    """StateProxy that never installs the periodic poll job.

    Harness tests drive synchronization explicitly, and a background poll would issue
    ``get_states`` calls against the mock API on its own schedule. Without a poll job, a failed
    synchronization falls back to StateProxy's backoff retry instead of waiting for the next poll.
    """

    async def _install_poll_job(self) -> None:
        self.poll_job = None


class HarnessEventStreamService(EventStreamService):
    """EventStreamService variant that suppresses close_streams() for test harness reuse.

    Module-scoped fixtures share a single HarnessHassette across many tests. Some test
    scenarios trigger ``hassette.shutdown()``, which normally closes the anyio memory streams
    inside ``EventStreamService``. Closed streams cannot be reopened, so subsequent tests in
    the same module would receive ``ClosedResourceError`` on every ``send_event`` call.

    By making ``close_streams()`` a no-op here, the streams remain open for the
    lifetime of the harness.  Explicit stream teardown is handled by
    ``HassetteHarness.stop()``, which calls ``_close_streams_now()`` directly —
    the only code path that should close streams in test context.

    So a drain-loop exit under the harness closes only the bus's receive clone, which lives inside
    ``BusService.serve()`` and closes when its loop ends: after a bus death, sends keep going into an
    undrained channel instead of being dropped. Dead-bus tests use a real ``Hassette``.
    """

    async def close_streams(self) -> None:
        """No-op in test context — streams are closed by HassetteHarness.stop() instead."""

    async def _close_streams_now(self) -> None:
        """Close streams unconditionally — bypasses the no-op override above."""
        await super().close_streams()


class HarnessIntegrationService(IntegrationService):
    """IntegrationService that keeps declarations and entity state in memory only.

    It never creates an ``EntityStore``, so the harness opens no ``hassette-state.db`` and never refuses one: each
    write job runs straight away with no storage step. The commit and ``set()`` rules (the replace-set commit, the
    restore check, the identical-``set()`` no-op, the owner check) are the base class's and hold unchanged. A write
    here never fails, so failed-write behavior needs the real service.
    """

    async def run_write(self, coro: Coroutine[Any, Any, T]) -> T:
        return await coro

    async def open_store(self) -> list[StoredRow]:
        return []

    async def persist_instance_set(
        self, instance: InstanceKey, entities: list[tuple[Declaration, EntityState]]
    ) -> None:
        pass

    async def persist_state(self, instance: InstanceKey, declaration: Declaration, state: EntityState) -> None:
        pass
