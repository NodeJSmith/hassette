from hassette import D
from hassette.app import App, AppConfig
from hassette.testing import AppTestHarness


class TrashReminderConfig(AppConfig):
    pass


class TrashReminder(App[TrashReminderConfig]):
    async def on_initialize(self):
        self.bus.on(
            topic="trash.reminder",
            handler=self.on_reminder,
            name="trash_reminder",
        )
        self.scheduler.run_in(
            self.announce, minutes=5, name="trash_announce"
        )

    async def announce(self) -> None:
        await self.bus.emit("trash.reminder", "Take out the trash")

    async def on_reminder(self, message: D.EventData[str]) -> None:
        # Hand the slow call to a background task and return.
        self.task_bucket.spawn(self.send_reminder(message))

    async def send_reminder(self, message: str) -> None:
        await self.api.call_service(
            "notify", "send_message", message=message
        )


async def test_reminder_is_sent():
    async with AppTestHarness(
        TrashReminder, config={"instance_name": "trash_reminder"}
    ) as harness:
        await harness.advance_time(minutes=5)

        # The handler has finished; the task it started may still be running.
        await harness.drain_task_bucket(timeout=2.0)

        harness.api_recorder.assert_called(
            "call_service",
            domain="notify",
            service="send_message",
            message="Take out the trash",
        )
