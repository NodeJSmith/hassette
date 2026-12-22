from unittest.mock import patch

from hassette import App, AppConfig
from hassette.testing import make_app


class PorchLight(App[AppConfig]):
    async def on_door_opened(self):
        self.task_bucket.spawn(self.light_porch(), name="light_porch")

    async def light_porch(self):
        await self.api.turn_on("light.porch")


async def test_lights_the_porch_in_the_background():
    async with make_app(PorchLight, {"instance_name": "porch"}) as app:
        # --8<-- [start:spy]
        bucket = app.task_bucket
        with patch.object(bucket, "spawn", wraps=bucket.spawn) as spawn:
            await app.on_door_opened()

        spawn.assert_called_once()
        # --8<-- [end:spy]
