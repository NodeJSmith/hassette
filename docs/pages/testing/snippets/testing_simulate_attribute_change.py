from hassette.testing import AppTestHarness

from my_apps.light_app import LightApp


async def test_simulate_attribute_change():
    async with AppTestHarness(
        LightApp, config={"instance_name": "light_app"}
    ) as harness:
        await harness.set_state("light.kitchen", "on", brightness=128)
        await harness.simulate_attribute_change(
            "light.kitchen", "brightness", new_value=255
        )

        # An attribute the light didn't have before
        await harness.simulate_attribute_change(
            "light.kitchen", "effect", old_value=None, new_value="rainbow"
        )
