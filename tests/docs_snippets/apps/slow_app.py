"""An app whose handler takes a moment, so a test has something to wait for."""

import asyncio

from hassette import App, AppConfig


class SlowApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_state_change("sensor.slow_device", handler=self.on_change, name="slow_device")

    async def on_change(self) -> None:
        await asyncio.sleep(0.05)
