from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights


async def test_reset_between_phases():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": "binary_sensor.motion",
            "light_entity": "light.hallway",
        },
    ) as harness:
        await harness.set_state("binary_sensor.motion", "off")
        await harness.simulate_state_change(
            "binary_sensor.motion", new_value="on"
        )
        harness.api.reset()  # ignore calls from the above simulate

        await harness.simulate_state_change(
            "binary_sensor.motion", new_value="off"
        )
        await harness.simulate_state_change(
            "binary_sensor.motion", new_value="on"
        )
        # Only the second motion event's call remains
        harness.api.assert_call_count(
            "turn_on", 1, entity_id="light.hallway"
        )
