from whenever import ZonedDateTime

from hassette import App, AppConfig
from hassette.testing import make_app


class PorchLight(App[AppConfig]):
    async def on_door_opened(self):
        if self.now().hour >= 20:
            await self.api.turn_on("light.porch")


async def test_turns_on_the_light_at_night():
    start = ZonedDateTime(2024, 6, 1, 22, 30, tz="America/Chicago")
    async with make_app(
        PorchLight,
        {"instance_name": "porch"},
        start=start,
        timezone="America/Chicago",
    ) as app:
        await app.on_door_opened()

        app.api.turn_on.assert_awaited_once_with("light.porch")


async def test_leaves_the_light_off_during_the_day():
    start = ZonedDateTime(2024, 6, 1, 14, 0, tz="America/Chicago")
    async with make_app(
        PorchLight,
        {"instance_name": "porch"},
        start=start,
        timezone="America/Chicago",
    ) as app:
        await app.on_door_opened()

        app.api.turn_on.assert_not_awaited()
