from whenever import Instant, ZonedDateTime

from hassette.testing import AppTestHarness

from my_apps.reminder import ReminderApp


async def test_set_time_variants():
    async with AppTestHarness(
        ReminderApp,
        config={"instance_name": "reminder_app"},
        start_time=Instant.from_utc(2024, 6, 1, 8, 0, 0),
    ) as harness:
        # From a UTC instant (most portable)
        await harness.set_time(Instant.from_utc(2024, 6, 1, 8, 30, 0))

        # From a ZonedDateTime: the same instant, shown in the harness timezone
        await harness.set_time(
            ZonedDateTime(2024, 6, 1, 9, 0, 0, tz="UTC")
        )
