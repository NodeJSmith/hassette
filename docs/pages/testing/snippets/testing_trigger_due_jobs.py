from whenever import Instant

from hassette.testing import AppTestHarness

from my_apps.reminder import ReminderApp


async def test_trigger_due_jobs():
    async with AppTestHarness(
        ReminderApp, config={"instance_name": "reminder_app"}
    ) as harness:
        harness.freeze_time(Instant.now())
        harness.advance_time(hours=1, seconds=1)

        count = await harness.trigger_due_jobs()
        assert count == 1
