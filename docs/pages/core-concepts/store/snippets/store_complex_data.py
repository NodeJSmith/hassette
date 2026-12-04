from dataclasses import dataclass, replace

from whenever import ZonedDateTime

from hassette import App, AppConfig


@dataclass(frozen=True)
class EnergyStats:
    total_kwh: float
    peak_usage: float
    last_updated: ZonedDateTime



class EnergyTrackerApp(App[AppConfig]):
    async def on_initialize(self):
        # Rebuild the stored stats, or start fresh
        stored = await self.store.get("energy_stats", type=EnergyStats)
        self.stats = stored or EnergyStats(0.0, 0.0, self.now())

        await self.scheduler.run_hourly(self.update_stats, name="update_stats")

    async def update_stats(self):
        current_usage = await self.get_current_usage()

        # Create a new stats object — do not mutate the existing one
        self.stats = replace(
            self.stats,
            total_kwh=self.stats.total_kwh + current_usage,
            peak_usage=max(self.stats.peak_usage, current_usage),
            last_updated=self.now(),
        )

        # Persist to the store
        await self.store.set("energy_stats", self.stats)
        self.logger.info("Updated stats: %s", self.stats)

    async def get_current_usage(self) -> float:
        state = await self.api.get_state("sensor.power_usage")
        return float(state.value)
