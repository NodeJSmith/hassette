from hassette import App, AppConfig
from hassette.exceptions import CommandNotSentError
from hassette.testing import AppTestHarness


class BinDay(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_state_change(
            "binary_sensor.front_door",
            changed_to="on",
            handler=self.on_door_open,
            name="front_door",
        )

    async def on_door_open(self) -> None:
        try:
            await self.api.call_service(
                "tts", "speak", message="It's bin day"
            )
        except CommandNotSentError:
            await self.api.turn_on("light.hallway", flash="short")


async def test_flashes_the_light_when_speech_fails():
    async with AppTestHarness(
        BinDay, config={"instance_name": "bin_day"}
    ) as harness:
        harness.api.set_outcome(
            "call_service",
            CommandNotSentError("not connected"),
            domain="tts",
        )
        await harness.simulate_state_change(
            "binary_sensor.front_door", old_value="off", new_value="on"
        )

        harness.api.assert_called("call_service", service="speak")
        harness.api.assert_called("turn_on", entity_id="light.hallway")
