from hassette.testing import AppTestHarness

from my_apps.motion_lights import MotionLights


async def test_get_calls():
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

        # --8<-- [start:records]
        call = harness.api.get_calls("turn_on")[0]
        assert call.method == "call_service"
        assert call.kwargs["target"] == {"entity_id": ["light.kitchen"]}
        # --8<-- [end:records]
