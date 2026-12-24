from hassette import App, AppConfig


class EnergyReportApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.scheduler.run_hourly(self.save_report, name="save_report")

    async def on_shutdown(self) -> None:
        # save_report's job no longer runs here, so call the method itself
        await self.save_report()

    async def save_report(self) -> None:
        self.logger.info("Report saved")
