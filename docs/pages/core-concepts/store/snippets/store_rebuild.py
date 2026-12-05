# --8<-- [start:types]
from pydantic import BaseModel
from whenever import ZonedDateTime

from hassette import App, AppConfig


class LightSnapshot(BaseModel):
    brightness: int
    color: tuple[int, int, int]
    taken_at: ZonedDateTime
# --8<-- [end:types]


class SnapshotApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        snap = LightSnapshot(
            brightness=200, color=(255, 180, 90), taken_at=self.now()
        )
        await self.store.set("snapshot", snap)
        await self.store.set("home", {"ann", "bob"})

        # --8<-- [start:rebuild]
        stored = await self.store.get("snapshot", type=LightSnapshot)
        home = await self.store.get("home", default=set[str](), type=set[str])
        # --8<-- [end:rebuild]
        if stored is not None:
            self.logger.info("%s at %s", stored.color, stored.taken_at)
        self.logger.info("home: %s", home)
