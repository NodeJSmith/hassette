# --8<-- [start:import]
from pydantic import BaseModel, ValidationError
# --8<-- [end:import]

from hassette import App, AppConfig


class Forecast(BaseModel):
    temp: float
    humidity: float


class ForecastApp(App[AppConfig]):
    async def fetch_forecast(self) -> Forecast:
        return Forecast(temp=72.0, humidity=45.0)

    async def on_initialize(self) -> None:
        # --8<-- [start:recover]
        try:
            forecast = await self.store.get_or_set("forecast", self.fetch_forecast, type=Forecast)
        except ValidationError:
            # A row written by an older Forecast: drop it and fetch a fresh one. If
            # fetch_forecast itself returns something that doesn't fit, this raises again.
            await self.store.delete("forecast")
            forecast = await self.store.get_or_set("forecast", self.fetch_forecast, type=Forecast)
        # --8<-- [end:recover]
        self.logger.info("Forecast: %s", forecast)
