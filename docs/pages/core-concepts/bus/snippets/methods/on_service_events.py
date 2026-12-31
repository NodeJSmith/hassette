from hassette import App


class ServiceWatchdogApp(App):
    async def on_initialize(self):
        # --8<-- [start:service]
        self.bus.on_hassette_service_failed(
            handler=self.on_service_failed,
            where=lambda event: event.payload.data.top_level,
            name="service_watchdog",
        )
        # --8<-- [end:service]

    async def on_service_failed(self):
        self.logger.warning("A Hassette service failed")
