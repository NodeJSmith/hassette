from hassette.testing import AppTestHarness, create_state_change_event

from my_apps.motion_lights import MotionLights


async def test_motion_with_hand_picked_timestamp():
    async with AppTestHarness(
        MotionLights,
        config={
            "instance_name": "motion_lights",
            "motion_entity": "binary_sensor.motion",
            "light_entity": "light.kitchen",
        },
    ) as harness:
        event = create_state_change_event(
            entity_id="binary_sensor.motion",
            old_value="off",
            new_value="on",
            old_attrs={"device_class": "motion"},
            new_attrs={"device_class": "motion"},
            timestamp="2026-11-01T05:00:01.000000+00:00",
        )

        await harness.simulate_event(event)
