from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class PorchLight(App[AppConfig]):
    async def on_shutdown(self):
        await self.api.turn_off("light.porch")


async def test_turns_the_light_off_at_shutdown():
    async with AppTestHarness(
        PorchLight, config={"instance_name": "porch_light"}
    ) as harness:
        recorder = harness.api_recorder

    recorder.assert_called("turn_off", entity_id="light.porch")
