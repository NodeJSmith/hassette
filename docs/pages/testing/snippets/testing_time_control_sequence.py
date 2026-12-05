from whenever import Instant

from hassette.testing import AppTestHarness

from my_apps.reminder import ReminderApp


async def test_reminder_fires_after_one_hour():
    async with AppTestHarness(
        ReminderApp, config={"instance_name": "reminder_app"}
    ) as harness:
        # 1. on_initialize already scheduled the job one hour after the real clock.
        #    Freeze at the real current time so the job's due time stays ahead.
        harness.freeze_time(Instant.now())

        # 2. Advance past the due time. Run times round to the whole second,
        #    so step one second further.
        harness.advance_time(hours=1, seconds=1)

        # 3. Fire any jobs whose due time is now <= frozen clock
        count = await harness.trigger_due_jobs()
        assert count == 1

        # 4. Assert your app made the expected API call
        harness.api_recorder.assert_called(
            "fire_event", event_type="reminder_fired"
        )
