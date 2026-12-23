"""Shared fixtures for unit/resources tests."""

from hassette_wire import ResourceStatus

from hassette.resources.base import Resource
from hassette.testing import wait_for


class ConcreteResource(Resource):
    """Minimal concrete Resource subclass for testing."""

    async def on_initialize(self) -> None:
        pass


async def wait_for_running(resource: Resource, timeout: float = 3.0) -> None:
    await wait_for(lambda: resource.status == ResourceStatus.RUNNING, desc="service RUNNING", timeout=timeout)
