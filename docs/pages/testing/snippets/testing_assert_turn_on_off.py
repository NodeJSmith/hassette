from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights


async def test_turn_on_is_recorded():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": "binary_sensor.motion",
            "light_entity": "light.kitchen",
        },
    ) as harness:
        await harness.set_state("binary_sensor.motion", "off")
        await harness.simulate_state_change(
            "binary_sensor.motion", new_value="on"
        )

        # Your app calls: await self.api.turn_on("light.kitchen")
        harness.api.assert_called("turn_on", entity_id="light.kitchen")

        # The same call, asserted as the service call it makes
        harness.api.assert_called(
            "call_service",
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
        )
