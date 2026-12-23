import pytest

from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class DoorUnavailableError(Exception):
    pass


class GarageDoor(App[AppConfig]):
    async def on_initialize(self):
        door = await self.api.get_state("cover.garage_door")
        if door.is_unavailable:
            await self.api.turn_on("light.garage_warning")
            raise DoorUnavailableError("cover.garage_door is offline")


async def test_warns_before_failing_when_the_door_is_offline():
    async with AppTestHarness(
        GarageDoor,
        config={"instance_name": "garage_door"},
        start_app=False,
    ) as harness:
        await harness.set_state("cover.garage_door", "unavailable")
        with pytest.raises(DoorUnavailableError):
            await harness.start_app()

        harness.api_recorder.assert_called(
            "turn_on", entity_id="light.garage_warning"
        )
