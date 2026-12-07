import pytest

from hassette.app import App, AppConfig
from hassette.testing import AppTestHarness


class GarageDoorConfig(AppConfig):
    pass


class GarageDoor(App[GarageDoorConfig]):
    async def on_initialize(self):
        raise RuntimeError("cover.garage_door is not configured")


async def test_initialize_failure_raises():
    with pytest.raises(RuntimeError, match="not configured"):
        async with AppTestHarness(
            GarageDoor, config={"instance_name": "garage_door"}
        ):
            pass
