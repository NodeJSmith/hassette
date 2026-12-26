from hassette import App, AppConfig
from hassette.testing import make_app


class LaundryCounter(App[AppConfig]):
    async def on_initialize(self):
        self.loads = self.integration.add_sensor("loads", name="Loads today")
        self.last = self.integration.add_sensor("last", name="Last load")

    async def record(self, count: int, load: str):
        await self.loads.set(count)
        await self.last.set(load)


async def test_records_the_count_and_the_load():
    async with make_app(LaundryCounter, {"instance_name": "laundry"}) as app:
        # --8<-- [start:check]
        await app.on_initialize()

        await app.record(3, "towels")

        app.loads.set.assert_awaited_once_with(3)
        app.last.set.assert_awaited_once_with("towels")
        # --8<-- [end:check]
