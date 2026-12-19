"""Shared fixtures for unit/resources tests."""


from hassette_wire import ResourceStatus

from hassette.resources.base import Resource
from hassette.testing import wait_for
from tests.support.mock_hassette import make_mock_hassette


class ConcreteResource(Resource):
    """Minimal concrete Resource subclass for testing."""

    async def on_initialize(self) -> None:
        pass


async def wait_for_running(resource: Resource, timeout: float = 3.0) -> None:
    await wait_for(lambda: resource.status == ResourceStatus.RUNNING, desc="service RUNNING", timeout=timeout)


def build_hassette(**overrides):
    """An unsealed make_mock_hassette(), so tests can set the children and readiness waits they need."""
    return make_mock_hassette(sealed=False, **overrides)
