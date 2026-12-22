import asyncio

from hassette import AppConfig, AppSync
from hassette.testing import make_app


class VisitCounter(AppSync[AppConfig]):
    def add_visitors(self, count: int) -> int:
        visits = self.store.sync.get("visits", 0) + count
        self.store.sync.set("visits", visits)
        return visits


async def test_counts_from_the_stored_value():
    async with make_app(
        VisitCounter, {"instance_name": "visits"}, store={"visits": 4}
    ) as app:
        visits = await asyncio.to_thread(app.add_visitors, 2)

        assert visits == 6
        assert await app.store.get("visits") == 6
