"""An app that watches a temperature sensor."""

from hassette import App, AppConfig


class ThermostatApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_state_change("sensor.temperature", handler=self.on_temperature, name="temperature")

    async def on_temperature(self) -> None:
        self.logger.info("Temperature changed")
