from hassette.testing import (
    AppTestHarness,
    DrainFailure,
    DrainTimeout,
)

from my_apps.motion_lights import MotionLights


async def test_drain_exception_handling():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": "binary_sensor.motion",
            "light_entity": "light.kitchen",
        },
    ) as harness:
        try:
            await harness.set_state("binary_sensor.motion", "off")
            await harness.simulate_state_change(
                "binary_sensor.motion", new_value="on"
            )
        except DrainFailure:
            # Catch any drain failure with a single except clause.
            raise


async def test_drain_specific_handling():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": "binary_sensor.motion",
            "light_entity": "light.kitchen",
        },
    ) as harness:
        try:
            await harness.set_state("binary_sensor.motion", "off")
            await harness.simulate_state_change(
                "binary_sensor.motion", new_value="on"
            )
        except DrainTimeout:
            # the message names the tasks and error handlers still running
            raise
