from hassette import App, AppConfig
from hassette.scheduler import Job
from hassette.testing import AppTestHarness

DOOR = "binary_sensor.front_door"


class DoorReminder(App[AppConfig]):
    reminder: Job | None = None

    async def on_initialize(self):
        self.bus.on_state_change(
            DOOR, changed_to="on", handler=self.on_open, name="opened"
        )
        self.bus.on_state_change(
            DOOR, changed_to="off", handler=self.on_close, name="closed"
        )

    async def on_open(self):
        self.reminder = self.scheduler.run_in(
            self.remind, minutes=10, name="door_reminder"
        )

    async def on_close(self):
        if self.reminder is not None:
            self.reminder.remove()
            self.reminder = None

    async def remind(self):
        await self.api.notify(
            "The front door is still open", "phone"
        )


async def test_closing_the_door_cancels_the_reminder():
    async with AppTestHarness(
        DoorReminder, config={"instance_name": "door"}
    ) as harness:
        await harness.set_state(DOOR, "off")

        await harness.simulate_state_change(DOOR, new_value="on")
        # --8<-- [start:next_run]
        jobs = {job.name: job for job in harness.scheduler.list_jobs()}
        due = harness.app.now().add(minutes=10)
        assert jobs["door_reminder"].next_run == due
        # --8<-- [end:next_run]

        await harness.simulate_state_change(DOOR, new_value="off")
        # --8<-- [start:removed]
        assert harness.scheduler.list_jobs() == []
        # --8<-- [end:removed]
