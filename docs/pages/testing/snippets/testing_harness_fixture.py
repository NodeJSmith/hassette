import pytest
from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights

MOTION = "binary_sensor.hallway"


@pytest.fixture
async def harness():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": MOTION,
            "light_entity": "light.hallway",
        },
    ) as harness:
        await harness.set_state(MOTION, "off")
        yield harness


async def test_motion_turns_the_light_on(harness):
    await harness.simulate_state_change(MOTION, new_value="on")

    harness.api.assert_called("turn_on", entity_id="light.hallway")


async def test_a_lost_sensor_changes_nothing(harness):
    await harness.simulate_state_change(MOTION, new_value="unavailable")

    harness.api.assert_not_called("turn_on")
