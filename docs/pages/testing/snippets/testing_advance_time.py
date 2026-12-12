from hassette.testing import AppTestHarness

from my_apps.reminder import ReminderApp


async def test_advance_time_variants():
    async with AppTestHarness(
        ReminderApp, config={"instance_name": "reminder_app"}
    ) as harness:
        await harness.advance_time(seconds=30)
        await harness.advance_time(minutes=5)
        await harness.advance_time(hours=1, minutes=30)  # combined
        await harness.advance_time()  # fire whatever is already due
