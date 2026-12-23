"""Probe: where does bus work land, and what does the harness drain see?

Reads what is waiting and running from ``BusService``, and moves the clock with ``advance_time``. ``../bus.md``
describes the output before #4736.
"""

import asyncio
import logging

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness

logging.disable(logging.WARNING)
RESULTS = {}


class Cfg(AppConfig):
    pass


class ProbeApp(App[Cfg]):
    async def on_initialize(self) -> None:
        self.raw_done = False
        self.debounce_ran = False
        self.duration_ran = False
        self.bus.on_state_change("sensor.raw", handler=self.on_raw, name="raw")
        self.bus.on_state_change("sensor.deb", handler=self.on_deb, name="deb", debounce=0.3)
        self.bus.on_state_change("sensor.dur", changed_to="on", handler=self.on_dur, name="dur", duration=0.3)
        self.bus.on_state_change("sensor.err", handler=self.on_err, name="err")

    async def on_raw(self, event: RawStateChangeEvent) -> None:
        async def later():
            await asyncio.sleep(0.2)
            self.raw_done = True

        asyncio.create_task(later(), name="probe:raw_child")  # noqa: RUF006

    async def on_deb(self, event: RawStateChangeEvent) -> None:
        self.debounce_ran = True

    async def on_dur(self, event: RawStateChangeEvent) -> None:
        self.duration_ran = True

    async def on_err(self, event: RawStateChangeEvent) -> None:
        raise ValueError("boom")


def names(bucket):
    return sorted(t.get_name() for t in bucket.pending_tasks())


def waiting(bs, app):
    return [(t.listener.identity.name, t.kind, t.due.format_iso()) for t in bs.waiting_timers(app.bus)]


def running(bs, app):
    return [t.get_name() for t in bs.running_work(app.bus)]


async def main():
    try:
        async with AppTestHarness(ProbeApp, config={"instance_name": "probe"}) as h:
            app = h.app
            bs = h._harness.bus_service
            RESULTS["buckets_distinct"] = (
                app.task_bucket is not app.bus.task_bucket,
                app.bus.task_bucket is not bs.task_bucket,
            )

            await h.simulate_state_change("sensor.raw", old_value="a", new_value="b")
            RESULTS["raw: drain returned, child done?"] = app.raw_done
            RESULTS["raw: running"] = running(bs, app)
            RESULTS["raw: app bucket"] = names(app.task_bucket)

            await h.simulate_state_change("sensor.deb", old_value="a", new_value="b")
            RESULTS["deb: ran after drain?"] = app.debounce_ran
            RESULTS["deb: waiting"] = waiting(bs, app)
            RESULTS["deb: running"] = running(bs, app)
            RESULTS["deb: bus_service bucket"] = names(bs.task_bucket)
            RESULTS["deb: dispatch idle"] = bs.is_dispatch_idle

            await h.simulate_state_change("sensor.dur", old_value="off", new_value="on")
            RESULTS["dur: ran after drain?"] = app.duration_ran
            RESULTS["dur: waiting"] = waiting(bs, app)
            RESULTS["dur: running"] = running(bs, app)
            RESULTS["dur: bus_service bucket"] = names(bs.task_bucket)

            await h.simulate_state_change("sensor.err", old_value="a", new_value="b")
            RESULTS["err: failures visible mid-test"] = [repr(e) for e in h.app_failures()]
            await h.advance_time(seconds=0.5)
            RESULTS["after advance: raw/deb/dur"] = (app.raw_done, app.debounce_ran, app.duration_ran)
    except Exception as e:
        RESULTS["exit raised"] = f"{type(e).__name__}: {e}"


asyncio.run(main())
for k, v in RESULTS.items():
    print(f"{k}: {v}")
