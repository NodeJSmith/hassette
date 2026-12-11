import asyncio

from whenever import Instant

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.testing import AppTestHarness

RAN: list[str] = []


class ProbeApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        pass

    async def job_a(self) -> None:
        RAN.append("a")

    async def job_b(self) -> None:
        RAN.append("b")


async def main(kick: bool) -> None:
    RAN.clear()
    async with AppTestHarness(ProbeApp, config={"instance_name": "probe"}) as h:
        h.freeze_time(Instant.now())
        r = h.app.scheduler.run_in(h.app.job_a, 60, name="a")
        if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
            await r
        await asyncio.sleep(0.05)
        h.advance_time(seconds=120)
        if kick:
            r = h.app.scheduler.run_in(h.app.job_b, 3600, name="b")
            if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
                await r
        await asyncio.sleep(0.05)
        count = await h.trigger_due_jobs()
        print(f"kick={kick} trigger_due_jobs returned {count}; jobs that ran: {RAN}")


asyncio.run(main(False))
asyncio.run(main(True))
