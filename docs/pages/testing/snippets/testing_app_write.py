from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class VisitCounter(App[AppConfig]):
    async def on_initialize(self):
        self.bus.on_state_change(
            "binary_sensor.front_door",
            changed_to="on",
            handler=self.count_visit,
            name="count_visit",
        )
        self.bus.on_state_change(
            "sensor.visits_today",
            changed_to="1",
            handler=self.announce_first_visit,
            name="first_visit",
        )

    async def count_visit(self):
        visits = await self.api.get_state("sensor.visits_today")
        count = int(visits.value or 0) + 1
        await self.api.set_state("sensor.visits_today", count)

    async def announce_first_visit(self):
        await self.api.turn_on("light.porch")


async def test_first_visit_turns_on_the_porch_light():
    async with AppTestHarness(
        VisitCounter, config={"instance_name": "visit_counter"}
    ) as harness:
        await harness.set_state("sensor.visits_today", "0")
        await harness.set_state("binary_sensor.front_door", "off")

        await harness.simulate_state_change(
            "binary_sensor.front_door", new_value="on"
        )

        # The app's own write ran its other handler
        harness.api.assert_called("turn_on", entity_id="light.porch")
        visits = await harness.api.get_state_raw("sensor.visits_today")
        assert visits["state"] == "1"
