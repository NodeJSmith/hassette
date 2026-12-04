from whenever import ZonedDateTime

from hassette import App, AppConfig


class MyApp(App[AppConfig]):
    async def on_initialize(self):
        # Store data
        await self.store.set("last_run", self.now())
        await self.store.set(
            "user_preferences", {"theme": "dark", "notifications": True}
        )

        # Retrieve data: type= rebuilds the stored datetime
        last_run = await self.store.get("last_run", type=ZonedDateTime)
        if last_run is not None:
            self.logger.info("Last run: %s", last_run)

        # Get with default value
        count = await self.store.get("run_count", default=0)
        await self.store.set("run_count", count + 1)

        # Delete data
        await self.store.delete("old_key")
