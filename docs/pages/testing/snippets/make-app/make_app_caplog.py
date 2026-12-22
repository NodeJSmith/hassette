import logging

from hassette import App, AppConfig
from hassette.testing import make_app


class DoorLog(App[AppConfig]):
    async def on_door_opened(self):
        self.logger.debug("Front door opened")


async def test_logs_the_door_opening(caplog):
    async with make_app(DoorLog, {"instance_name": "door"}) as app:
        # --8<-- [start:set_level]
        caplog.set_level(logging.DEBUG, logger=app.logger.name)
        # --8<-- [end:set_level]
        await app.on_door_opened()

    assert "Front door opened" in caplog.text
