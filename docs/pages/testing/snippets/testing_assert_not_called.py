from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights


async def test_assert_not_called():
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

        # MotionLights only turns lights on, so nothing turned the light off
        harness.api.assert_not_called("turn_off")
