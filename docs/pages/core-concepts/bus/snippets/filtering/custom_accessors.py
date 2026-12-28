from hassette import A, App, AppConfig, P
from hassette.events import CallServiceEvent, RawStateChangeEvent


class MyApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        # Only handle turn_on calls that ask for full brightness
        full_brightness = P.ValueIs(source=A.get_service_data_key("brightness_pct"), condition=100)
        self.bus.on_call_service(domain="light", service="turn_on", handler=self.on_full_brightness, where=full_brightness, name="full_brightness_turn_on")

        # Check a nested attribute value using a dotted path
        city_match = P.ValueIs(
            source=A.get_path("payload.data.new_state.attributes.geolocation.locality"),
            condition="San Francisco",
        )
        # Fire even when only attributes change, not the main state value
        self.bus.on_state_change(
            "sensor.my_device_location",
            handler=self.on_location_change,
            changed=False,
            where=city_match,
            name="device_location",
        )

    async def on_full_brightness(self, event: CallServiceEvent) -> None: ...
    async def on_location_change(self, event: RawStateChangeEvent) -> None: ...
