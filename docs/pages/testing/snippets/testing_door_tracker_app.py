from dataclasses import dataclass

from whenever import ZonedDateTime

from hassette import App, AppConfig
from hassette.events import RawStateChangeEvent


@dataclass(frozen=True)
class DoorOpening:
    opened_at: ZonedDateTime
    context_id: str


class DoorTrackerConfig(AppConfig):
    door_entity: str


class DoorTracker(App[DoorTrackerConfig]):
    async def on_initialize(self):
        self.openings: list[DoorOpening] = []
        self.bus.on_state_change(
            self.app_config.door_entity,
            changed_to="on",
            handler=self.record_opening,
            name="door_opened",
        )

    async def record_opening(self, event: RawStateChangeEvent):
        opening = DoorOpening(
            opened_at=event.payload.time_fired,
            context_id=event.payload.context.id,
        )
        self.openings.append(opening)
