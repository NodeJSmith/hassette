from whenever import ZonedDateTime

from hassette.testing import AppTestHarness

from my_apps.reminder import ReminderApp


async def test_reminder_scheduled_from_the_start_time():
    start_time = ZonedDateTime(2024, 6, 1, 8, 0, tz="America/Chicago")
    async with AppTestHarness(
        ReminderApp,
        config={"instance_name": "reminder_app"},
        start_time=start_time,
        timezone="America/Chicago",
    ) as harness:
        assert harness.app.now() == start_time

        await harness.advance_time(hours=1)
        harness.api_recorder.assert_called(
            "fire_event", event_type="reminder_fired"
        )
