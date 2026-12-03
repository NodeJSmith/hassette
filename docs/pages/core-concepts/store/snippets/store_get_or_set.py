from hassette import App, AppConfig


class WeatherApp(App[AppConfig]):
    async def fetch_weather(self) -> dict[str, float]:
        return {"temp": 72.0, "humidity": 45.0}

    async def on_initialize(self) -> None:
        # --8<-- [start:get_or_set]
        data = await self.store.get_or_set("weather", self.fetch_weather, ttl=3600)
        # --8<-- [end:get_or_set]
        self.logger.info("Weather: %s", data)
