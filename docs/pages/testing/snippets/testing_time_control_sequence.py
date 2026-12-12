from hassette.testing import AppTestHarness

from my_apps.reminder import ReminderApp


async def test_reminder_fires_after_one_hour():
    async with AppTestHarness(
        ReminderApp, config={"instance_name": "reminder_app"}
    ) as harness:
        # The clock is frozen, so on_initialize's job is due exactly one hour out.
        count = await harness.advance_time(hours=1)
        assert count == 1

        harness.api_recorder.assert_called(
            "fire_event", event_type="reminder_fired"
        )
