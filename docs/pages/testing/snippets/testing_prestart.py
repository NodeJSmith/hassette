from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class GarageAlert(App[AppConfig]):
    async def on_initialize(self):
        door = await self.api.get_state("cover.garage_door")
        if door.value == "open":
            await self.api.turn_on("light.garage_warning")


async def test_warns_when_the_door_is_open_at_startup():
    async with AppTestHarness(
        GarageAlert,
        config={"instance_name": "garage_alert"},
        start_app=False,
    ) as harness:
        await harness.set_state("cover.garage_door", "open")
        await harness.start_app()

        harness.api_recorder.assert_called(
            "turn_on", entity_id="light.garage_warning"
        )
