from hassette.testing import make_app

from my_apps.motion_lights import MotionLights

CONFIG = {
    "instance_name": "motion_lights",
    "motion_entity": "binary_sensor.hallway",
    "light_entity": "light.hallway",
}


async def test_lights_on_turns_on_the_light():
    # --8<-- [start:block]
    async with make_app(MotionLights, CONFIG) as app:
        await app.lights_on()

        app.api.turn_on.assert_awaited_once_with("light.hallway")
    # --8<-- [end:block]
