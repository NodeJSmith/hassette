from hassette import App, AppConfig
from hassette.testing import ApiCall, AppTestHarness


class GarageCloser(App[AppConfig]):
    async def on_initialize(self) -> None:
        # Saved first, so a restart mid-close still knows about it.
        await self.store.set("closing", True)
        await self.api.call_service(
            "cover", "close_cover", entity_id="cover.garage_door"
        )


async def test_saves_before_closing():
    async with AppTestHarness(
        GarageCloser,
        config={"instance_name": "garage_closer"},
        start_app=False,
    ) as harness:
        saved: list[object] = []

        async def read_store(_call: ApiCall) -> None:
            saved.append(await harness.app.store.get("closing"))

        harness.api.set_outcome(
            "call_service", read_store, service="close_cover"
        )
        await harness.start_app()

        assert saved == [True]
