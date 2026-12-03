from hassette import App, AppConfig


class MyApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        run_count = await self.store.get("run_count", default=0) + 1
        await self.store.set("run_count", run_count)
        self.logger.info("Run count: %s", run_count)
