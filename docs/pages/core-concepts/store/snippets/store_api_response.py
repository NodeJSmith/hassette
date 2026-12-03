from pydantic import BaseModel
from whenever import ZonedDateTime

from hassette import App, AppConfig


class WeatherEntry(BaseModel):
    fetched_at: ZonedDateTime
    forecast: dict[str, float]


class WeatherApp(App[AppConfig]):
    async def on_initialize(self):
        await self.scheduler.run_every(
            self.update_weather, seconds=60, name="weather_poll"
        )

    async def get_weather(self, location: str) -> dict[str, float]:
        key = f"weather:{location}"

        # Check the store first
        raw = await self.store.get(key)
        if raw is not None:
            entry = WeatherEntry.model_validate(raw)
            # Reuse the stored forecast if less than 30 minutes old
            if entry.fetched_at > self.now().subtract(minutes=30):
                self.logger.info("Using stored weather for %s", location)
                return entry.forecast

        # Fetch a fresh forecast from the API
        self.logger.info("Fetching fresh weather for %s", location)
        forecast = await self.fetch_weather_api(location)
        entry = WeatherEntry(fetched_at=self.now(), forecast=forecast)
        await self.store.set(key, entry)
        return forecast

    async def fetch_weather_api(self, location: str) -> dict[str, float]:
        # Your external API call here
        return {"temperature": 72.0}

    async def update_weather(self):
        weather = await self.get_weather("New York")
        await self.api.set_state(
            "sensor.weather_forecast",
            str(weather["temperature"]),
        )
