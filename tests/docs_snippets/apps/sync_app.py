"""An app that turns a light on through the synchronous API."""

from hassette import AppConfig, AppSync


class SyncApp(AppSync[AppConfig]):
    def on_initialize_sync(self) -> None:
        self.bus.sync.on_state_change("binary_sensor.motion", changed_to="on", handler=self.on_motion, name="motion_on")

    def on_motion(self) -> None:
        self.api.sync.turn_on("light.kitchen", domain="light")
