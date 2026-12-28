from hassette.testing import AppTestHarness

from my_apps.door_history import DoorHistory


async def test_door_history_records_the_triggering_event():
    async with AppTestHarness(
        DoorHistory,
        config={
            "instance_name": "door_history",
            "door_entity": "binary_sensor.front_door",
        },
    ) as harness:
        await harness.set_state("binary_sensor.front_door", "off")
        event = await harness.simulate_state_change(
            "binary_sensor.front_door", new_value="on"
        )

        # Assert the behavior first: the app recorded one opening.
        assert len(harness.app.openings) == 1

        # Then use the returned event to check the opening came from this
        # change, not from an event fired during app startup.
        opening = harness.app.openings[0]
        assert opening.context_id == event.payload.context.id
