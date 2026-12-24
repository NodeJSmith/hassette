from hassette.testing import AppTestHarness

from my_apps.slow_app import SlowApp


async def test_with_custom_timeout():
    async with AppTestHarness(
        SlowApp, config={"instance_name": "slow_app"}
    ) as harness:
        await harness.set_state("sensor.slow_device", "off")
        await harness.simulate_state_change(
            "sensor.slow_device", new_value="on", timeout=5.0
        )
