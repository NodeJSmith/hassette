# --8<-- [start:types]
from pydantic import BaseModel, TypeAdapter
from whenever import ZonedDateTime

from hassette import App, AppConfig

PEOPLE = TypeAdapter(set[str])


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
        raw = await self.store.get("snapshot")
        if raw is not None:
            snap = LightSnapshot.model_validate(raw)

        home = PEOPLE.validate_python(await self.store.get("home", default=[]))
        # --8<-- [end:rebuild]
        self.logger.info("%s at %s, home: %s", snap.color, snap.taken_at, home)
