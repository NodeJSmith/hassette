from hassette.testing import AppTestHarness

from my_apps.sync_app import SyncApp


async def test_sync_call_is_recorded():
    async with AppTestHarness(
        SyncApp, config={"instance_name": "sync_app"}
    ) as harness:
        await harness.set_state("binary_sensor.motion", "off")
        await harness.simulate_state_change(
            "binary_sensor.motion", new_value="on"
        )

        # Your app calls: self.api.sync.turn_on("light.kitchen", domain="light")
        harness.api.assert_called(
            "turn_on", entity_id="light.kitchen", domain="light"
        )
