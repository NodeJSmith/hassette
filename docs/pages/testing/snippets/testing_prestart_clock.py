from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class DoorLeftOpen(App[AppConfig]):
    async def on_initialize(self):
        door = await self.api.get_state("cover.garage_door")
        open_for = door.time_since_last_change
        if open_for and open_for.total("minutes") >= 10:
            await self.api.turn_on("light.garage_warning")


async def test_warns_about_a_door_already_open_for_ten_minutes():
    async with AppTestHarness(
        DoorLeftOpen,
        config={"instance_name": "door_left_open"},
        start_app=False,
    ) as harness:
        await harness.set_state("cover.garage_door", "open")
        await harness.advance_time(minutes=10)
        await harness.start_app()

        harness.api_recorder.assert_called(
            "turn_on", entity_id="light.garage_warning"
        )
