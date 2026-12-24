from hassette import App, AppConfig
from hassette.exceptions import OutcomeUnknownError, ResponseTimeoutError
from hassette.testing import AppTestHarness


class DoorbellApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_state_change(
            "binary_sensor.doorbell", handler=self.on_ring, name="doorbell"
        )

    async def on_ring(self) -> None:
        try:
            await self.api.call_service(
                "counter",
                "increment",
                target={"entity_id": "counter.rings"},
                wait_for_ack=True,
            )
        except OutcomeUnknownError:
            # The increment may or may not have applied, so don't retry it.
            await self.api.fire_event("doorbell_count_unconfirmed")


async def test_unconfirmed_increment_is_not_retried():
    async with AppTestHarness(
        DoorbellApp, config={"instance_name": "doorbell_app"}
    ) as harness:
        harness.api.set_outcome(
            "call_service",
            ResponseTimeoutError("'call_service' (id 7): no response"),
            domain="counter",
        )
        await harness.set_state("binary_sensor.doorbell", "off")
        await harness.simulate_state_change(
            "binary_sensor.doorbell", new_value="on"
        )

        harness.api.assert_call_count("call_service", 1, service="increment")
        harness.api.assert_called(
            "fire_event", event_type="doorbell_count_unconfirmed"
        )
