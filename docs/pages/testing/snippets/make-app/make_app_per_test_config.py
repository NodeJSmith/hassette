from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from hassette import App, AppConfig
from hassette.testing import make_app


class NightLightConfig(AppConfig):
    brightness: int = 40


class NightLight(App[NightLightConfig]):
    async def on_motion(self):
        await self.api.turn_on(
            "light.hallway", brightness=self.app_config.brightness
        )


@asynccontextmanager
async def night_light(**config: object) -> AsyncIterator[NightLight]:
    values = {"instance_name": "night", **config}
    async with make_app(NightLight, values) as app:
        # Stubs every test needs go here.
        yield app


async def test_uses_the_default_brightness():
    async with night_light() as app:
        await app.on_motion()

        app.api.turn_on.assert_awaited_once_with(
            "light.hallway", brightness=40
        )


async def test_uses_the_configured_brightness():
    async with night_light(brightness=10) as app:
        await app.on_motion()

        app.api.turn_on.assert_awaited_once_with(
            "light.hallway", brightness=10
        )
