import asyncio

from whenever import Instant

from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class P(App[AppConfig]):
    async def on_initialize(self):
        pass


async def main():
    async with AppTestHarness(P, config={"instance_name": "p"}) as h:
        await h.set_state("sensor.temp", "71.0")
        print("view1", h.app.states.sensor["temp"].value, "get1", h.app.states.get("sensor.temp").value)
        await h.set_state("sensor.temp", "72.0")
        print(
            "view2",
            h.app.states.sensor["temp"].value,
            "get2",
            h.app.states.get("sensor.temp").value,
            "raw2",
            h.harness.state_proxy.states["sensor.temp"]["state"]
            if hasattr(h, "harness")
            else h.require_harness().state_proxy.states["sensor.temp"]["state"],
        )
        h.freeze_time(Instant.from_utc(2026, 1, 1, 12))
        await h.simulate_state_change("sensor.temp", old_value="72.0", new_value="73.0")
        await h.simulate_state_change("sensor.temp", old_value="73.0", new_value="74.0")
        raw = h.require_harness().state_proxy.states["sensor.temp"]["state"]
        print("after two frozen simulations: raw", raw, "view", h.app.states.sensor["temp"].value)


asyncio.run(main())
