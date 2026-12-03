from pydantic import BaseModel, JsonValue
from whenever import ZonedDateTime

from hassette import App, AppConfig


class Stamped(BaseModel):
    stored_at: ZonedDateTime
    value: JsonValue


class DataStoreApp(App[AppConfig]):
    async def get_fresh_data(
        self, key: str, max_age_minutes: int = 60
    ) -> JsonValue:
        """Return the stored data if recent enough, or None."""
        raw = await self.store.get(f"data:{key}")
        if raw is not None:
            entry = Stamped.model_validate(raw)
            cutoff = self.now().subtract(minutes=max_age_minutes)
            if entry.stored_at > cutoff:
                return entry.value

        # Data too old or not found
        return None

    async def set_stamped_data(self, key: str, value: JsonValue) -> None:
        """Store data alongside a timestamp for age checks."""
        entry = Stamped(stored_at=self.now(), value=value)
        await self.store.set(f"data:{key}", entry)
