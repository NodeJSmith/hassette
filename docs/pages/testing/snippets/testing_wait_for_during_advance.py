import asyncio

from hassette import P
from hassette.app import App, AppConfig
from hassette.testing import AppTestHarness, wait_for
from hassette.types import Topic

DOOR = "binary_sensor.front_door"


class DoorAlertConfig(AppConfig):
    pass


class DoorAlert(App[DoorAlertConfig]):
    async def on_initialize(self):
        self.bus.on_state_change(
            DOOR,
            changed_to="on",
            duration=600,
            handler=self.warn,
            name="front_door_left_open",
        )

    async def warn(self) -> None:
        await self.api.call_service("light", "turn_on", entity_id="light.hall")
        await self.bus.wait_for(
            f"{Topic.HASS_EVENT_STATE_CHANGED!s}.{DOOR}",
            where=P.StateTo("off"),
            timeout=30,
        )
        await self.api.call_service("light", "turn_off", entity_id="light.hall")


async def test_light_goes_off_when_the_door_closes():
    async with AppTestHarness(
        DoorAlert, config={"instance_name": "door_alert"}
    ) as harness:
        await harness.simulate_state_change(
            DOOR, old_value="off", new_value="on"
        )

        advance = asyncio.create_task(harness.advance_time(minutes=10))
        await wait_for(lambda: bool(harness.api_recorder.calls))  # light is on
        await harness.simulate_state_change(
            DOOR, old_value="on", new_value="off"
        )
        await advance

        harness.api_recorder.assert_called(
            "call_service",
            domain="light",
            service="turn_off",
            entity_id="light.hall",
        )
