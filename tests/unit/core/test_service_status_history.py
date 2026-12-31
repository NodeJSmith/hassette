"""Which lifecycle changes of the root's own services are recorded, and what a resource keeps about its status."""

from unittest.mock import MagicMock

import pytest
from hassette_wire import ResourceStatus

from hassette.core.core import Hassette
from hassette.core.database.telemetry.lifecycle_rows import LifecycleChange, ServiceDetails
from hassette.resources.lifecycle import handle_failed, handle_running, handle_starting
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.conftest import ConcreteResource


class Root:
    """A stand-in root that records service status through ``Hassette``'s own method."""

    def __init__(self) -> None:
        self._failed_services: set[str] = set()
        self.session_manager = MagicMock()

    def rows(self) -> list[LifecycleChange]:
        return [call.args[0]() for call in self.session_manager.write_lifecycle_row.call_args_list]


def service_of(root: Root, *, top_level: bool) -> ConcreteResource:
    hassette = make_mock_hassette(sealed=False)
    hassette.record_service_status = lambda resource: Hassette.record_service_status(root, resource)  # pyright: ignore[reportArgumentType]
    resource = ConcreteResource(hassette)
    resource.parent = hassette if top_level else None  # pyright: ignore[reportAttributeAccessIssue]
    return resource


async def test_a_failure_and_the_recovery_after_it_are_recorded() -> None:
    root = Root()
    service = service_of(root, top_level=True)

    await handle_running(service)
    await handle_failed(service, ValueError("boom"))
    await handle_starting(service)
    await handle_running(service)

    failed, recovered = root.rows()
    assert (failed.kind, failed.from_status, failed.to_status) == ("service", "running", "failed")
    assert failed.details == ServiceDetails(service="ConcreteResource", exception_type="ValueError", error="boom")
    assert (recovered.from_status, recovered.to_status) == ("starting", "running")
    assert recovered.details == ServiceDetails(service="ConcreteResource")


async def test_a_resource_the_root_does_not_own_records_nothing() -> None:
    root = Root()
    nested = service_of(root, top_level=False)

    await handle_failed(nested, ValueError("boom"))

    assert root.rows() == []


@pytest.mark.parametrize("then_running", [False, True])
async def test_status_error_lasts_as_long_as_the_failure(then_running: bool) -> None:
    resource = service_of(Root(), top_level=False)
    error = ValueError("boom")

    await handle_failed(resource, error)
    if then_running:
        await handle_running(resource)

    assert resource.status_error is (None if then_running else error)
    assert resource.status_changed_at is not None
    assert resource.status == (ResourceStatus.RUNNING if then_running else ResourceStatus.FAILED)
