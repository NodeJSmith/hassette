from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class BedtimeApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.mode = await self.store.get("mode", default="awake")


async def test_bedtime_restores_its_mode() -> None:
    async with AppTestHarness(
        BedtimeApp,
        config={"instance_name": "bedtime"},
        store={"mode": "asleep"},
    ) as harness:
        assert harness.app.mode == "asleep"

        await harness.app.store.set("mode", "awake")
        assert await harness.app.store.get("mode") == "awake"
