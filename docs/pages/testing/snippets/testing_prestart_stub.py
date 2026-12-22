from unittest.mock import AsyncMock

from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class DoorHistory(App[AppConfig]):
    async def on_initialize(self):
        since = self.now().subtract(hours=24)
        entries = await self.api.get_history("cover.garage_door", since)
        if not entries:
            await self.api.turn_on("light.garage_warning")


async def test_warns_when_the_door_has_no_history():
    async with AppTestHarness(
        DoorHistory,
        config={"instance_name": "door_history"},
        start_app=False,
    ) as harness:
        get_history = AsyncMock(return_value=[])
        harness.api_recorder.get_history = get_history
        await harness.start_app()

        get_history.assert_awaited_once()
        harness.api_recorder.assert_called(
            "turn_on", entity_id="light.garage_warning"
        )
