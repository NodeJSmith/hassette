import asyncio

from hassette import AppConfig, AppSync
from hassette.testing import make_app


class VisitCounter(AppSync[AppConfig]):
    def count_visit(self) -> int:
        visits = self.store.sync.get("visits", 0) + 1
        self.store.sync.set("visits", visits)
        return visits


async def test_counts_from_the_stored_value():
    # --8<-- [start:store]
    async with make_app(
        VisitCounter, {"instance_name": "visits"}, store={"visits": 4}
    ) as app:
        visits = await asyncio.to_thread(app.count_visit)

        assert visits == 5
        assert await app.store.get("visits") == 5
    # --8<-- [end:store]
