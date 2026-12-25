from hassette import App, AppConfig
from hassette.testing import AppTestHarness

BATTERY = "sensor.door_lock_battery"


class BatteryCheck(App[AppConfig]):
    async def on_initialize(self):
        self.logger.debug("Watching %s", BATTERY)
        self.bus.on_state_change(
            BATTERY,
            changed_to="unavailable",
            handler=self.on_unavailable,
            name="battery_unavailable",
        )

    async def on_unavailable(self):
        self.logger.warning("No battery reading from the door lock")


async def test_warns_when_the_battery_reading_is_lost(caplog):
    async with AppTestHarness(
        BatteryCheck, config={"instance_name": "battery"}
    ) as harness:
        await harness.set_state(BATTERY, "80")
        # --8<-- [start:clear]
        caplog.clear()
        await harness.simulate_state_change(
            BATTERY, new_value="unavailable"
        )

        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == harness.app.logger.name
        ]
        assert messages == ["No battery reading from the door lock"]
        # --8<-- [end:clear]


async def test_logs_what_it_watches(caplog):
    # --8<-- [start:debug]
    config = {"instance_name": "battery", "log_level": "DEBUG"}
    async with AppTestHarness(BatteryCheck, config=config):
        assert f"Watching {BATTERY}" in caplog.text
    # --8<-- [end:debug]
