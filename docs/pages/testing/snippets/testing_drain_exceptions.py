import pytest

from hassette.app import App, AppConfig
from hassette.testing import AppTestHarness, DrainTimeout, HandlerError


class ThermostatConfig(AppConfig):
    pass


class Thermostat(App[ThermostatConfig]):
    async def on_initialize(self):
        await self.bus.on_state_change(
            "sensor.living_room", handler=self.on_temperature, name="temperature"
        )

    async def on_temperature(self):
        raise ValueError("setpoint out of range")


async def test_handler_failure_matched_by_original_type():
    async with AppTestHarness(Thermostat, config={"instance_name": "thermostat"}) as harness:
        with pytest.RaisesGroup(ValueError):
            await harness.simulate_state_change(
                "sensor.living_room", old_value="20", new_value="35"
            )


async def test_either_drain_outcome():
    async with AppTestHarness(Thermostat, config={"instance_name": "thermostat"}) as harness:
        try:
            await harness.simulate_state_change(
                "sensor.living_room", old_value="20", new_value="35"
            )
        except HandlerError as exc:
            # exc.exceptions holds each original exception; each carries one
            # note naming what failed, such as "handler: <listener>"
            assert isinstance(exc.exceptions[0], ValueError)
        except DrainTimeout:
            # the message names the pending tasks and, when relevant, a debounce hint
            raise
