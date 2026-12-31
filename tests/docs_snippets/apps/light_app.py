"""An app that reacts to a light's brightness and to ``light.turn_on`` calls."""

from hassette import App, AppConfig


class LightApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_attribute_change("light.kitchen", "brightness", handler=self.on_brightness, name="brightness")
        self.bus.on_call_service("light", "turn_on", handler=self.on_turn_on, name="light_turn_on")

    async def on_brightness(self) -> None:
        self.logger.info("Brightness changed")

    async def on_turn_on(self) -> None:
        self.logger.info("light.turn_on was called")
