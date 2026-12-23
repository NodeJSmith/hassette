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
        await harness.simulate_state_change(
            "binary_sensor.motion", old_value="off", new_value="on"
        )

        calls = harness.api.get_calls("turn_on")
        assert calls[0].method == "call_service"
        assert calls[0].kwargs["target"] == {"entity_id": ["light.kitchen"]}
