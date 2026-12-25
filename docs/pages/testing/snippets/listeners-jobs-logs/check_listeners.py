from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class WindowAlertConfig(AppConfig):
    windows: list[str]


class WindowAlert(App[WindowAlertConfig]):
    async def on_initialize(self):
        for window in self.app_config.windows:
            self.bus.on_state_change(
                window,
                changed_to="on",
                handler=self.on_open,
                name=f"open_{window}",
            )

    async def on_open(self):
        await self.api.notify("A window is open", "phone")


async def test_listens_to_every_configured_window():
    windows = [
        "binary_sensor.kitchen_window",
        "binary_sensor.bedroom_window",
    ]
    async with AppTestHarness(
        WindowAlert,
        config={"instance_name": "windows", "windows": windows},
    ) as harness:
        # --8<-- [start:names]
        names = {
            listener.identity.name
            for listener in harness.bus.get_listeners()
        }
        assert names == {
            "open_binary_sensor.kitchen_window",
            "open_binary_sensor.bedroom_window",
        }
        # --8<-- [end:names]
