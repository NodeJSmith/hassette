import pytest
from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights


async def test_bad_state_fails_once():
    with pytest.raises(ValueError, match="bad state"):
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

    # Exactly the one failure the test expected, nothing else.
    assert len(harness.app_failures()) == 1
