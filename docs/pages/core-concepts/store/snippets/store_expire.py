from hassette import App, AppConfig


class MyApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        payload = {"temp": 72, "humidity": 45}
        # --8<-- [start:expire]
        # expires in 1 hour
        await self.store.set("weather_data", payload, ttl=3600)
        # --8<-- [end:expire]
