from hassette import AppConfig, AppSync


class SensorApp(AppSync[AppConfig]):
    def on_initialize_sync(self) -> None:
        reading = 72.5
        # --8<-- [start:sync]
        self.store.sync.set("temp", reading, ttl=300)
        val = self.store.sync.get("temp")
        # --8<-- [end:sync]
        self.logger.info("Stored reading: %s", val)
