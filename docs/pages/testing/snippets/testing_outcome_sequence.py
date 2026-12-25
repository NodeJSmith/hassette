from hassette.exceptions import CommandNotSentError
from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights


async def test_outcome_sequence():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": "binary_sensor.motion",
            "light_entity": "light.hallway",
        },
    ) as harness:
        # --8<-- [start:sequence]
        error = CommandNotSentError("not connected")

        # Every service call fails
        harness.api.set_outcome("call_service", error)
        # ... the first phase of the test ...

        # Service calls work again
        harness.api.set_outcome("call_service", None)
        # ... the second phase ...

        # Only the second turn_on from here fails
        harness.api.set_outcome("turn_on", [None, error])
        # --8<-- [end:sequence]
