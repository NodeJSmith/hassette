from hassette import App, AppConfig
from hassette.models.helpers import CreateCounterParams


class MotionCycleConfig(AppConfig):
    cycle_counter_entity: str = "counter.motionapp_cycles"


class MotionCycleApp(App[MotionCycleConfig]):
    cycle_counter_id: str = "motionapp_cycles"

    async def on_initialize(self) -> None:
        await self.ensure_cycle_counter()
        self.bus.on_state_change(
            "binary_sensor.motion",
            handler=self.on_motion,
            name="motion_cycle",
        )

    async def on_motion(self) -> None:
        await self.api.helpers.increment(
            self.app_config.cycle_counter_entity
        )

    async def ensure_cycle_counter(self) -> None:
        for record in await self.api.helpers.list("counter"):
            if record.id == self.cycle_counter_id:
                return
        await self.api.helpers.create(
            CreateCounterParams(name=self.cycle_counter_id, initial=0)
        )
