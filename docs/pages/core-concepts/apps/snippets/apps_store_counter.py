from hassette import App, AppConfig


class CounterApp(App[AppConfig]):
    counter: int

    async def on_initialize(self):
        # --8<-- [start:store_counter]
        # Load counter from the store, defaulting to 0
        self.counter = await self.store.get("counter", default=0)

        # Increment and save back
        self.counter += 1
        await self.store.set("counter", self.counter)
        # --8<-- [end:store_counter]
