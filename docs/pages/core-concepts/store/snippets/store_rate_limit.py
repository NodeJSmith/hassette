from whenever import ZonedDateTime

from hassette import App, AppConfig, P


class WaterLeakAlertApp(App[AppConfig]):
    async def on_initialize(self):
        await self.bus.on_state_change(
            "binary_sensor.water_leak",
            handler=self.on_leak_detected,
            where=P.StateTo("on"),
            name="water_leak",
        )

    async def on_leak_detected(self):
        """Send notification, but not more than once every 4 hours."""
        key = "last_leak_notification"

        # Check when we last sent a notification (stored as an ISO string)
        raw = await self.store.get(key)
        if isinstance(raw, str):
            last_sent = ZonedDateTime.parse_iso(raw)
            if last_sent > self.now().subtract(hours=4):
                since = self.now() - last_sent
                self.logger.info("Skipping notification - last sent %s ago", since)
                return

        # Send the notification (replace mobile_app_phone with your own)
        await self.api.call_service(
            "notify",
            "mobile_app_phone",
            message="Water leak detected!",
            title="Alert",
        )

        # Record the current time
        await self.store.set(key, self.now())
        self.logger.info("Leak notification sent")
