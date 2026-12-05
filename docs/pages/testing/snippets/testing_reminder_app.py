from hassette import App, AppConfig


class ReminderApp(App[AppConfig]):
    async def on_initialize(self):
        await self.scheduler.run_in(self.remind, hours=1, name="reminder")

    async def remind(self) -> None:
        await self.api.fire_event("reminder_fired")
