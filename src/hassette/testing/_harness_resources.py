"""Resource subclasses the test harness runs in place of their production counterparts."""

from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from hassette.config import HassetteConfig
from hassette.core.core import Hassette
from hassette.core.event_stream_service import EventStreamService
from hassette.core.integration_service import IntegrationService
from hassette.core.integration_store import InstanceKey, StoredRow
from hassette.core.state_proxy import StateProxy
from hassette.integration.declarations import Declaration, EntityState
from hassette.resources.base import Resource
from hassette.resources.service import Service
from hassette.types.enums import FailureKind

T = TypeVar("T")


@dataclass(frozen=True)
class FailureReport:
    """One failure reported to ``RecordingHassette.report_failure()``."""

    source: Resource
    """The resource whose work failed."""

    exc: BaseException
    """The original exception."""

    kind: FailureKind
    """When it happened, which decides when ``AppTestHarness`` reads it."""

    label: str
    """What failed, as ``<what>: <name>``; ``AppTestHarness`` notes it on the exception."""


class RecordingHassette(Hassette):
    """Hassette subclass the test harness runs: it collects failure reports and skips startup waits.

    Overrides these methods to make the harness lifecycle work:
    - should_skip_dependency_check: prevents startup from blocking on unmet deps.
    - wait_for_ready: returns True immediately so services do not deadlock during
      harness-controlled startup.
    - report_failure: collects each reported failure (once per exception object) for ``take_failures()``.
    - report_service_failure: collects the failure through ``report_failure()`` instead of routing it, so a
      required service failing in a shared harness never latches a fatal reason or requests shutdown.

    A standalone ``HassetteHarness`` collects but never reads, so its reports stay here until it is discarded.
    """

    failure_reports: list[FailureReport]
    """Failures reported and not yet taken, in report order."""

    def __init__(self, config: HassetteConfig) -> None:
        super().__init__(config)
        self.failure_reports = []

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

    def report_failure(self, source: Resource, exc: BaseException, kind: FailureKind, *, label: str = "") -> None:
        """Collect the report, ignoring an exception object already collected (one task awaiting another)."""
        if any(report.exc is exc for report in self.failure_reports):
            return
        self.failure_reports.append(FailureReport(source, exc, kind, label or source.unique_name))

    def report_service_failure(self, service: Service, exc: BaseException) -> None:
        """Collect the failure as a ``RUNTIME`` report, unless shutdown has begun.

        Mirrors ``route_service_failure()``, which doesn't treat a failure after shutdown began as one.
        """
        if self.shutdown_event.is_set() or self.fatal_shutdown_reason is not None:
            return
        self.report_failure(service, exc, FailureKind.RUNTIME, label=f"service: {service.unique_name}")

    def take_failures(self, owner: Resource, kind: FailureKind) -> list[FailureReport]:
        """Remove and return the ``kind`` reports whose source is ``owner`` or sits under it, in report order.

        Reports whose source is this ``Hassette`` itself are taken too: they come from user code the harness couldn't
        attribute to an owner (an error handler that isn't a resource's bound method; see ``make_stub_executor()``).
        With one app per harness, as ``AppTestHarness`` has, that code belongs to the app under test.
        """
        taken: list[FailureReport] = []
        kept: list[FailureReport] = []
        for report in self.failure_reports:
            owned = report.source is self or is_under(report.source, owner)
            (taken if report.kind is kind and owned else kept).append(report)
        self.failure_reports = kept
        return taken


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

    Module-scoped fixtures share a single RecordingHassette across many tests. Some test
    scenarios trigger ``hassette.shutdown()``, which normally closes the anyio memory streams
    inside ``EventStreamService``. Closed streams cannot be reopened, so subsequent tests in
    the same module would receive ``ClosedResourceError`` on every ``send_event`` call.

    By making ``close_streams()`` a no-op here, the streams remain open for the
    lifetime of the harness.  Explicit stream teardown is handled by
    ``HassetteHarness.stop()``, which calls ``_close_streams_now()`` directly —
    the only code path that should close streams in test context.

    So a drain-loop exit under the harness (``BusService.close_event_streams()``) closes only the
    bus's own receive clone: after a bus death, sends keep going into an undrained channel instead of
    being dropped. Dead-bus tests use a real ``Hassette``.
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


def is_under(resource: Resource, owner: Resource) -> bool:
    """Whether ``resource`` is ``owner`` or has it on its parent chain."""
    current: Resource | None = resource
    while current is not None:
        if current is owner:
            return True
        if current.parent is current:  # a root that names itself as its own parent ends the chain
            return False
        current = current.parent
    return False
