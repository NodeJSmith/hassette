from hassette import App, AppConfig, P


class MotionCounterApp(App[AppConfig]):
    async def on_initialize(self):
        # Restore counter from the store, or start at 0
        self.motion_count = await self.store.get("motion_count", default=0)
        self.logger.info("Motion count restored: %s", self.motion_count)

        await self.bus.on_state_change(
            "binary_sensor.motion",
            handler=self.on_motion,
            where=P.StateTo("on"),
            name="motion_counter",
        )

    async def on_motion(self, event):
        self.motion_count += 1
        await self.store.set("motion_count", self.motion_count)
        self.logger.info("Total motion events: %s", self.motion_count)
