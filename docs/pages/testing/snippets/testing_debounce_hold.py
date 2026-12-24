from hassette.app import App, AppConfig
from hassette.testing import AppTestHarness


class DoorAlertConfig(AppConfig):
    pass


class DoorAlert(App[DoorAlertConfig]):
    async def on_initialize(self):
        self.bus.on_state_change(
            "binary_sensor.front_door",
            changed_to="on",
            duration=600,
            handler=self.warn,
            name="front_door_left_open",
        )

    async def warn(self) -> None:
        await self.api.call_service(
            "notify", "send_message", message="The front door is open"
        )


async def test_warns_after_ten_minutes():
    async with AppTestHarness(
        DoorAlert, config={"instance_name": "door_alert"}
    ) as harness:
        await harness.set_state("binary_sensor.front_door", "off")
        await harness.simulate_state_change(
            "binary_sensor.front_door", new_value="on"
        )

        await harness.advance_time(minutes=9)
        harness.api.assert_not_called("call_service")

        await harness.advance_time(minutes=1)
        harness.api.assert_called(
            "call_service",
            domain="notify",
            service="send_message",
            message="The front door is open",
        )
