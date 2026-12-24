from hassette.testing import AppTestHarness, make_state_dict

from my_apps.thermostat import ThermostatApp


async def test_thermostat_state_seeding():
    async with AppTestHarness(
        ThermostatApp, config={"instance_name": "thermostat_app"}
    ) as harness:
        # Seed a single entity
        await harness.set_state(
            "sensor.temperature", "20.5", unit_of_measurement="°C"
        )

        # Seed complete states for several entities at once
        await harness.set_states(
            [
                make_state_dict("sensor.humidity", "55"),
                make_state_dict(
                    "climate.living_room",
                    "heat",
                    {"temperature": 21},
                    last_changed="2026-03-01T11:00:00+00:00",
                ),
            ]
        )
