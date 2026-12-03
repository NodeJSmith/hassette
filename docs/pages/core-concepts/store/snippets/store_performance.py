from typing import cast

from hassette import App, AppConfig


class OptimizedApp(App[AppConfig]):
    async def on_initialize(self):
        # Load from the store once into an instance variable
        raw = await self.store.get("settings", default={})
        self.settings = cast("dict[str, str]", raw)

        # Use the in-memory copy throughout the app's lifetime
        setting = self.settings.get("some_setting")
        self.logger.info("Setting: %s", setting)

    async def on_shutdown(self):
        # Persist changes back to the store at shutdown
        await self.store.set("settings", self.settings)
