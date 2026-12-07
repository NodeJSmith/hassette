"""Integration tests for AppTestHarness.

Tests the full lifecycle: setup, app initialization, event simulation, teardown,
config validation, and state preservation.
"""

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from hassette_wire import ResourceStatus

from hassette import D, context
from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.events import CallServiceEvent, RawStateChangeEvent
from hassette.events.hassette import HassetteAppStateEvent, HassetteServiceEvent
from hassette.models import states
from hassette.schemas import NeedsRestartInfo
from hassette.testing import AppConfigurationError, AppTestHarness, RecordingApi, wait_for
from hassette.testing._harness import HassetteHarness
from hassette.testing._harness_support import Timeouts
from hassette.utils import date_utils

if TYPE_CHECKING:
    from pathlib import Path

# Class names don't start with "Test" to avoid pytest collection warnings.


async def wait_for_calls(calls: list[Any], *, count: int = 1, desc: str = "handler called") -> None:
    await wait_for(lambda: len(calls) == count, desc=desc)


class SensorConfig(AppConfig):
    """Minimal AppConfig subclass for testing."""

    test_entity: str = "sensor.test"


class SensorApp(App[SensorConfig]):
    """Minimal App subclass for integration testing."""

    handler_calls: list[Any]

    async def on_initialize(self) -> None:
        self.handler_calls = []
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="sensor_change")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.handler_calls.append(event)


class RequiredFieldConfig(AppConfig):
    """AppConfig with a required field (no default)."""

    required_field: str


class RequiredFieldApp(App[RequiredFieldConfig]):
    """App whose config has a required field."""

    async def on_initialize(self) -> None:
        pass


async def test_basic_lifecycle():
    """AppTestHarness starts and stops cleanly; harness.app is a SensorApp in RUNNING state."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        assert isinstance(harness.app, SensorApp)
        assert harness.app.status == ResourceStatus.RUNNING


async def test_omitted_instance_name_fails():
    """A harness app needs an instance_name like any configured app; there is no default."""
    with pytest.raises(AppConfigurationError, match="has no instance_name"):
        async with AppTestHarness(SensorApp, config={}):
            pass


async def test_api_recorder_is_recording_api():
    """harness.api_recorder is a RecordingApi instance."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        assert isinstance(harness.api_recorder, RecordingApi)


async def test_bus_scheduler_states_exposed():
    """harness.bus, harness.scheduler, harness.states are the app's actual resources."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        assert harness.bus is harness.app.bus
        assert harness.scheduler is harness.app.scheduler
        assert harness.states is harness.app.states


async def test_bad_config_raises_app_configuration_error():
    """Passing an invalid config raises AppConfigurationError with the app class name."""
    # RequiredFieldApp needs "required_field" — passing nothing should fail
    with pytest.raises(AppConfigurationError) as exc_info:
        async with AppTestHarness(RequiredFieldApp, config={"instance_name": "required_field_app"}):
            pass

    error = exc_info.value
    assert "RequiredFieldApp" in str(error)
    assert error.app_cls is RequiredFieldApp
    assert error.original_error is not None


async def test_config_hermetic_ignores_env(monkeypatch: pytest.MonkeyPatch):
    """Env vars are not picked up by hermetic validation."""
    # Even if TEST_ENTITY env var is set, the hermetic factory should ignore it
    monkeypatch.setenv("TEST_ENTITY", "sensor.from_env")

    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        # test_entity should be the default "sensor.test", not "sensor.from_env"
        assert harness.app.app_config.test_entity == "sensor.test"


async def test_cleanup_on_aenter_failure():
    """If __aenter__ fails partway through, exit stack unwinds (no leaked ContextVar state)."""
    # Capture the ContextVar state before
    before = context.HASSETTE_INSTANCE.get(None)

    class BrokenApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            raise RuntimeError("Intentional failure during on_initialize")

    with pytest.raises(RuntimeError, match="Intentional failure"):
        async with AppTestHarness(BrokenApp, config={"instance_name": "broken_app"}):
            pass  # Should not reach here

    # ContextVar should be reset to its pre-test state
    after = context.HASSETTE_INSTANCE.get(None)
    assert after is before, f"ContextVar leaked: before={before!r}, after={after!r}"


class InitFailureError(Exception):
    pass


class InitFailsApp(App[SensorConfig]):
    async def on_initialize(self) -> None:
        raise InitFailureError("cover.garage_door is not configured")


async def test_initialize_failure_raises_original_promptly():
    """An ``on_initialize`` exception is raised from harness entry as itself, well before the readiness timeout."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(InitFailureError, match=r"cover\.garage_door") as exc_info:
        async with AppTestHarness(InitFailsApp, config={"instance_name": "init_fails"}):
            pass
    elapsed = loop.time() - started

    assert elapsed < Timeouts.WAIT_FOR_READY / 2, f"startup failure took {elapsed:.2f}s"
    notes = exc_info.value.__notes__
    assert any("InitFailsApp" in n and "init_fails" in n for n in notes), notes


async def test_appsync_initialize_failure_raises_original():
    """An ``AppSync`` app's ``on_initialize_sync`` failure surfaces the same way, through the sync hook's thread."""

    class FailingSyncApp(AppSync[SensorConfig]):
        def on_initialize_sync(self) -> None:
            raise InitFailureError("sync registration failed")

    with pytest.raises(InitFailureError, match="sync registration failed"):
        async with AppTestHarness(FailingSyncApp, config={"instance_name": "failing_sync_app"}):
            pass


async def test_initialize_hang_still_times_out(monkeypatch: pytest.MonkeyPatch):
    """An ``on_initialize`` that never returns still ends in the readiness ``TimeoutError``."""
    harness_start = HassetteHarness.start

    async def start_then_shorten_app_timeout(self: HassetteHarness) -> None:
        # Shorten only the app's readiness wait; the harness's own services keep the full timeout.
        await harness_start(self)
        monkeypatch.setattr(Timeouts, "WAIT_FOR_READY", 0.2)

    monkeypatch.setattr(HassetteHarness, "start", start_then_shorten_app_timeout)

    class HangsApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await asyncio.Event().wait()

    with pytest.raises(TimeoutError, match="HangsApp"):
        async with AppTestHarness(HangsApp, config={"instance_name": "hangs"}):
            pass


async def test_teardown_failure_does_not_mask_startup_failure(monkeypatch: pytest.MonkeyPatch):
    """A teardown step that raises after a failed startup becomes a note on the startup failure, not its replacement."""

    async def failing_shutdown(_app: App) -> None:
        raise OSError("teardown broke")

    monkeypatch.setattr(AppTestHarness, "_safe_app_shutdown", staticmethod(failing_shutdown))
    before = context.HASSETTE_INSTANCE.get(None)

    with pytest.raises(InitFailureError) as exc_info:
        async with AppTestHarness(InitFailsApp, config={"instance_name": "init_fails"}):
            pass

    assert any("OSError: teardown broke" in n for n in exc_info.value.__notes__), exc_info.value.__notes__
    assert context.HASSETTE_INSTANCE.get(None) is before


async def test_teardown_failure_does_not_mask_test_body_failure(monkeypatch: pytest.MonkeyPatch):
    """The same holds at exit: a failing test body stays the failure, with the teardown failure as a note."""

    async def failing_shutdown(_app: App) -> None:
        raise OSError("teardown broke")

    monkeypatch.setattr(AppTestHarness, "_safe_app_shutdown", staticmethod(failing_shutdown))

    with pytest.raises(AssertionError, match="body failed") as exc_info:
        async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}):
            raise AssertionError("body failed")

    assert any("OSError: teardown broke" in n for n in exc_info.value.__notes__), exc_info.value.__notes__


async def test_teardown_failure_raises_after_clean_body(monkeypatch: pytest.MonkeyPatch):
    """With nothing else failing, a teardown failure raises as itself."""

    async def failing_shutdown(_app: App) -> None:
        raise OSError("teardown broke")

    monkeypatch.setattr(AppTestHarness, "_safe_app_shutdown", staticmethod(failing_shutdown))

    with pytest.raises(OSError, match="teardown broke"):
        async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}):
            pass


async def test_sequential_tests_dont_collide():
    """Two sequential async with blocks do not raise 'already set' ContextVar errors."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness1:
        assert harness1.app is not None

    # Second block should work without error
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness2:
        assert harness2.app is not None


async def test_manifest_is_per_instance_not_on_class():
    """The harness gives the app instance its own manifest without touching the class."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        assert harness.app.app_manifest is not None
        assert harness.app.app_manifest.class_name == "SensorApp"
        # The synthesized manifest lives on the instance, never on the shared class.
        assert "app_manifest" not in SensorApp.__dict__


async def test_recording_api_injected_via_constructor():
    """AppTestHarness injects RecordingApi via api_factory constructor parameter."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        assert isinstance(harness.app.api, RecordingApi)


async def test_auto_tmpdir_created_and_cleaned():
    """Without tmp_path, a tmpdir is auto-created and removed after exit."""
    captured_data_dir: list[Path] = []

    class DirCapturingApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            captured_data_dir.append(self.hassette.config.data_dir)

    async with AppTestHarness(DirCapturingApp, config={"instance_name": "dir_capturing_app"}):
        pass

    assert len(captured_data_dir) == 1
    data_dir = captured_data_dir[0]
    # The directory should not exist after exit (cleaned up)
    assert not data_dir.exists(), f"tmpdir {data_dir} was not cleaned up"


async def test_simulate_state_change_triggers_handler():
    """simulate_state_change fires the bus handler and it completes before the call returns."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        assert harness.app.handler_calls == []

        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")

        assert len(harness.app.handler_calls) == 1


async def test_api_recorder_records_calls():
    """When the app calls self.api.turn_on(), api_recorder captures the call."""

    class CallsApiApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_state_change("sensor.test", handler=self.on_change, name="api_change")

        async def on_change(self, event: RawStateChangeEvent) -> None:
            await self.api.turn_on("light.kitchen")

    async with AppTestHarness(CallsApiApp, config={"instance_name": "calls_api_app"}) as harness:
        harness.api_recorder.assert_not_called("turn_on")

        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")

        harness.api_recorder.assert_called("turn_on", entity_id="light.kitchen")


async def test_set_state_seeds_proxy():
    """set_state populates the StateProxy so states.get() returns the value."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        await harness.set_state("light.kitchen", "on", brightness=255)

        state = harness.app.states.get("light.kitchen")
        assert state is not None
        assert state.entity_id == "light.kitchen"


async def test_set_state_does_not_fire_events():
    """set_state is silent — no bus events, no handler invocations."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        # SensorApp listens to sensor.test — setting its state should NOT trigger the handler
        await harness.set_state("sensor.test", "25.5")

        assert harness.app.handler_calls == [], "set_state should not fire bus events"


async def test_set_states_multiple():
    """set_states seeds multiple entities at once."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        await harness.set_states(
            {
                "light.kitchen": "on",
                "sensor.temp": ("25.5", {"unit_of_measurement": "°C"}),
                "switch.fan": "off",
            }
        )

        assert harness.app.states.get("light.kitchen") is not None
        assert harness.app.states.get("sensor.temp") is not None
        assert harness.app.states.get("switch.fan") is not None


async def test_simulate_state_change_drains_handlers():
    """simulate_state_change returns only after the handler has fully completed."""

    class SlowHandlerApp(App[SensorConfig]):
        handler_finished: bool = False

        async def on_initialize(self) -> None:
            self.handler_finished = False
            await self.bus.on_state_change("sensor.test", handler=self.slow_handler, name="slow_handler")

        async def slow_handler(self, event: RawStateChangeEvent) -> None:
            await asyncio.sleep(0.05)  # Simulate async work
            self.handler_finished = True

    async with AppTestHarness(SlowHandlerApp, config={"instance_name": "slow_handler_app"}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        assert harness.app.handler_finished, "Handler should have completed before simulate returned"


async def test_simulate_call_service():
    """simulate_call_service sends a call_service event through the bus without error."""
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        # Verify the method executes without raising — the event is sent through the bus
        await harness.simulate_call_service("light", "turn_on")


async def test_simulate_attribute_change_uses_explicit_state():
    """When state= is passed, simulate_attribute_change uses it instead of proxy lookup.

    Patches simulate_state_change to capture the call args, verifying the explicit
    state= value is forwarded rather than the cached proxy value.
    """
    async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}) as harness:
        await harness.set_state("sensor.test", "20.0")

        # Patch simulate_state_change to capture call args without actually sending
        with patch.object(harness, "simulate_state_change", new_callable=AsyncMock) as mock_ssc:
            await harness.simulate_attribute_change(
                "sensor.test",
                "unit_of_measurement",
                old_value="°C",
                new_value="°F",
                state="25.0",
            )

            mock_ssc.assert_called_once()
            call_kwargs = mock_ssc.call_args
            # The state values should be "25.0" (explicit), not "20.0" (cached)
            assert call_kwargs.kwargs["old_value"] == "25.0"
            assert call_kwargs.kwargs["new_value"] == "25.0"


async def test_simulate_state_change_typed_di_state_new():
    """Handler with D.StateNew[BinarySensorState] receives a valid typed model."""
    received: list[states.BinarySensorState] = []

    class BinarySensorApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_state_change("binary_sensor.test", handler=self.on_change, name="binary_change")

        async def on_change(self, new_state: D.StateNew[states.BinarySensorState]) -> None:
            received.append(new_state)

    async with AppTestHarness(BinarySensorApp, config={"instance_name": "binary_sensor_app"}) as harness:
        await harness.simulate_state_change("binary_sensor.test", old_value="off", new_value="on")
        await wait_for(lambda: len(received) == 1, desc="state_new handler called")
        assert isinstance(received[0], states.BinarySensorState)
        assert received[0].value is True  # "on" converts to True
        assert received[0].entity_id == "binary_sensor.test"


async def test_simulate_state_change_typed_di_state_old():
    """Handler with D.StateOld[BinarySensorState] receives a valid typed model."""
    received: list[states.BinarySensorState] = []

    class BinarySensorOldApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_state_change("binary_sensor.test", handler=self.on_change, name="binary_old_change")

        async def on_change(self, old_state: D.StateOld[states.BinarySensorState]) -> None:
            received.append(old_state)

    async with AppTestHarness(BinarySensorOldApp, config={"instance_name": "binary_sensor_old_app"}) as harness:
        await harness.simulate_state_change("binary_sensor.test", old_value="off", new_value="on")
        await wait_for(lambda: len(received) == 1, desc="state_old handler called")
        assert isinstance(received[0], states.BinarySensorState)
        assert received[0].value is False  # "off" converts to False
        assert received[0].entity_id == "binary_sensor.test"


async def test_simulate_state_change_none_old_value():
    """old_value=None produces None old_state dict; D.MaybeStateOld returns None."""
    received_old: list[Any] = []

    class NewEntityApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_state_change("binary_sensor.test", handler=self.on_change, name="new_entity_change")

        async def on_change(self, old_state: D.MaybeStateOld[states.BinarySensorState]) -> None:
            received_old.append(old_state)

    async with AppTestHarness(NewEntityApp, config={"instance_name": "new_entity_app"}) as harness:
        await harness.simulate_state_change("binary_sensor.test", old_value=None, new_value="on")
        await wait_for(lambda: len(received_old) == 1, desc="maybe_state_old handler called")
        assert received_old[0] is None


async def test_simulate_state_change_none_new_value():
    """new_value=None produces None new_state dict (entity removed)."""
    received: list[RawStateChangeEvent] = []

    class RemovedEntityApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_state_change("binary_sensor.test", handler=self.on_change, name="removed_entity_change")

        async def on_change(self, event: RawStateChangeEvent) -> None:
            received.append(event)

    async with AppTestHarness(RemovedEntityApp, config={"instance_name": "removed_entity_app"}) as harness:
        await harness.simulate_state_change("binary_sensor.test", old_value="on", new_value=None)
        await wait_for(lambda: len(received) == 1, desc="removed_entity handler called")
        assert received[0].payload.data.new_state is None


async def test_simulate_call_service_typed_di_domain():
    """Handler with D.Domain receives the correct domain string."""
    received_domains: list[str] = []

    class CallServiceApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_call_service(handler=self.on_call, name="call_service_domain")

        async def on_call(self, domain: D.Domain) -> None:
            received_domains.append(domain)

    async with AppTestHarness(CallServiceApp, config={"instance_name": "call_service_app"}) as harness:
        await harness.simulate_call_service("light", "turn_on")
        await wait_for(lambda: len(received_domains) == 1, desc="call_service domain handler called")
        assert received_domains[0] == "light"


async def test_simulate_call_service_is_real_call_service_event():
    """simulate_call_service produces a real CallServiceEvent (not SimpleNamespace)."""
    received_events: list[Any] = []

    class EventCapturingApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_call_service(handler=self.on_call, name="call_service_event")

        async def on_call(self, event: CallServiceEvent) -> None:
            received_events.append(event)

    async with AppTestHarness(EventCapturingApp, config={"instance_name": "event_capturing_app"}) as harness:
        await harness.simulate_call_service("light", "turn_on", brightness=255)
        await wait_for(lambda: len(received_events) == 1, desc="call_service event handler called")
        event = received_events[0]
        assert isinstance(event, CallServiceEvent)
        assert event.payload.data.domain == "light"
        assert event.payload.data.service == "turn_on"
        assert event.payload.data.service_data == {"brightness": 255}


async def test_simulate_attribute_change_typed_di():
    """Handler with D.StateNew[SensorState] works through the attribute change delegation path."""
    received: list[states.SensorState] = []

    class TempSensorApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_attribute_change(
                "sensor.test", "unit_of_measurement", handler=self.on_attr, name="attr_change"
            )

        async def on_attr(self, new_state: D.StateNew[states.SensorState]) -> None:
            received.append(new_state)

    async with AppTestHarness(TempSensorApp, config={"instance_name": "temp_sensor_app"}) as harness:
        await harness.set_state("sensor.test", "25.5")
        await harness.simulate_attribute_change(
            "sensor.test",
            "unit_of_measurement",
            old_value="°C",
            new_value="°F",
        )
        await wait_for(lambda: len(received) == 1, desc="attr_change handler called")
        assert isinstance(received[0], states.SensorState)
        assert received[0].entity_id == "sensor.test"


async def test_simulate_attribute_change_without_set_state():
    """simulate_attribute_change uses 'unknown' as state when entity is not seeded."""
    received_old: list[Any] = []
    received_new: list[Any] = []

    class UnseededAttrApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_state_change(
                "sensor.unseeded",
                changed=False,
                handler=self.on_change,
                name="unseeded_attr_change",
            )

        async def on_change(
            self,
            old: D.StateOld[states.SensorState],
            new: D.StateNew[states.SensorState],
        ) -> None:
            received_old.append(old)
            received_new.append(new)

    async with AppTestHarness(UnseededAttrApp, config={"instance_name": "unseeded_attr_app"}) as harness:
        await harness.simulate_attribute_change("sensor.unseeded", "temperature", old_value=20, new_value=25)
        await wait_for(lambda: len(received_new) == 1, desc="unseeded attr handler called")
        # State falls back to "unknown" when entity is not seeded.
        # The type registry converts "unknown" to None for SensorState.
        assert received_new[0].value is None
        assert received_old[0].value is None


@pytest.mark.parametrize(
    ("bus_method", "simulate_method", "simulate_args", "simulate_kwargs"),
    [
        pytest.param("on_component_loaded", "simulate_component_loaded", ("my_component",), {}, id="component_loaded"),
        pytest.param("on_hassette_message", "simulate_hassette_message", ("tracker_done",), {}, id="hassette_message"),
        pytest.param(
            "on_service_registered", "simulate_service_registered", ("light", "turn_on"), {}, id="service_registered"
        ),
        pytest.param(
            "on_hassette_service_failed",
            "simulate_hassette_service_failed",
            ("MyService",),
            {"exception": RuntimeError("boom")},
            id="hassette_service_failed",
        ),
    ],
)
async def test_simulate_fires_handler(
    bus_method: str, simulate_method: str, simulate_args: tuple[Any, ...], simulate_kwargs: dict[str, Any]
):
    """Each simulate_* method fires the handler registered via the matching bus subscription method."""
    calls: list[Any] = []

    class SimulateApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await getattr(self.bus, bus_method)(handler=self.on_event, name=bus_method)

        async def on_event(self) -> None:
            calls.append(True)

    async with AppTestHarness(SimulateApp, config={"instance_name": "simulate_app"}) as harness:
        await getattr(harness, simulate_method)(*simulate_args, **simulate_kwargs)
        await wait_for_calls(calls, desc=f"{bus_method} handler called")


async def test_simulate_hassette_service_status():
    """simulate_hassette_service_status fires on_hassette_service_status handler."""
    received: list[HassetteServiceEvent] = []

    class ServiceStatusApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_hassette_service_status(handler=self.on_status, name="service_status")

        async def on_status(self, event: HassetteServiceEvent) -> None:
            received.append(event)

    async with AppTestHarness(ServiceStatusApp, config={"instance_name": "service_status_app"}) as harness:
        await harness.simulate_hassette_service_status("MyService", ResourceStatus.RUNNING)
        # Filter by sentinel resource_name — startup services use real names, never "MyService"
        my_events = [e for e in received if e.payload.data.resource_name == "MyService"]
        assert len(my_events) == 1


async def test_simulate_hassette_service_crashed():
    """simulate_hassette_service_crashed fires on_hassette_service_crashed handler."""
    calls: list[Any] = []

    class ServiceCrashedApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_hassette_service_crashed(handler=self.on_crashed, name="service_crashed")

        async def on_crashed(self) -> None:
            calls.append(True)

    async with AppTestHarness(ServiceCrashedApp, config={"instance_name": "service_crashed_app"}) as harness:
        await harness.simulate_hassette_service_crashed("MyService")
        await wait_for_calls(calls, desc="service_crashed handler called")


async def test_simulate_hassette_service_started():
    """simulate_hassette_service_started fires on_hassette_service_started handler."""
    received: list[HassetteServiceEvent] = []

    class ServiceStartedApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_hassette_service_started(handler=self.on_started, name="service_started")

        async def on_started(self, event: HassetteServiceEvent) -> None:
            received.append(event)

    async with AppTestHarness(ServiceStartedApp, config={"instance_name": "service_started_app"}) as harness:
        await harness.simulate_hassette_service_started("MyService")
        # Filter by sentinel resource_name — startup services use real names, never "MyService"
        my_events = [e for e in received if e.payload.data.resource_name == "MyService"]
        assert len(my_events) == 1


async def test_simulate_hassette_service_ready():
    """simulate_hassette_service_ready fires with ready=True and RUNNING status."""
    received: list[HassetteServiceEvent] = []

    class ServiceReadyApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_hassette_service_status(handler=self.on_status, name="service_ready_status")

        async def on_status(self, event: HassetteServiceEvent) -> None:
            received.append(event)

    async with AppTestHarness(ServiceReadyApp, config={"instance_name": "service_ready_app"}) as harness:
        await harness.simulate_hassette_service_ready("MyService")
        my_events = [e for e in received if e.payload.data.resource_name == "MyService"]
        assert len(my_events) == 1
        assert my_events[0].payload.data.ready is True
        assert my_events[0].payload.data.status == ResourceStatus.RUNNING


async def test_simulate_websocket_connected():
    """simulate_websocket_connected fires on_websocket_connected handler."""
    calls: list[Any] = []

    class WsConnectedApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_websocket_connected(handler=self.on_connected, name="ws_connected")

        async def on_connected(self) -> None:
            calls.append(True)

    async with AppTestHarness(WsConnectedApp, config={"instance_name": "ws_connected_app"}) as harness:
        await harness.simulate_websocket_connected()
        await wait_for_calls(calls, desc="ws_connected handler called")


async def test_simulate_websocket_disconnected():
    """simulate_websocket_disconnected fires on_websocket_disconnected handler."""
    calls: list[Any] = []

    class WsDisconnectedApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_websocket_disconnected(handler=self.on_disconnected, name="ws_disconnected")

        async def on_disconnected(self) -> None:
            calls.append(True)

    async with AppTestHarness(WsDisconnectedApp, config={"instance_name": "ws_disconnected_app"}) as harness:
        await harness.simulate_websocket_disconnected()
        await wait_for_calls(calls, desc="ws_disconnected handler called")


async def test_simulate_app_state_changed():
    """simulate_app_state_changed fires on_app_state_changed handler."""
    received: list[HassetteAppStateEvent] = []

    class AppStateApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_app_state_changed(handler=self.on_state, name="app_state_changed")

        async def on_state(self, event: HassetteAppStateEvent) -> None:
            received.append(event)

    async with AppTestHarness(AppStateApp, config={"instance_name": "app_state_app"}) as harness:
        await harness.simulate_app_state_changed(ResourceStatus.STOPPING)
        # Filter by STOPPING — startup emits RUNNING/STARTING, teardown emits STOPPING
        stopping_events = [e for e in received if e.payload.data.status == ResourceStatus.STOPPING]
        assert len(stopping_events) == 1


async def test_simulate_app_state_changed_carries_needs_restart():
    """A simulated FAILED change delivers the needs-restart flag it was given on the event payload."""
    received: list[HassetteAppStateEvent] = []
    flag = NeedsRestartInfo(reason="work still running", flagged_at=date_utils.now())

    class FlaggedApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_app_state_changed(
                handler=self.on_state, status=ResourceStatus.FAILED, name="app_state_failed"
            )

        async def on_state(self, event: HassetteAppStateEvent) -> None:
            received.append(event)

    async with AppTestHarness(FlaggedApp, config={"instance_name": "flagged_app"}) as harness:
        await harness.simulate_app_state_changed(
            ResourceStatus.FAILED, exception=RuntimeError("hung"), needs_restart=flag
        )
        [event] = received
        assert event.payload.data.needs_restart is flag


async def test_simulate_app_running():
    """simulate_app_running fires on_app_running handler."""
    received: list[HassetteAppStateEvent] = []

    class AppRunningApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_app_running(handler=self.on_running, name="app_running")

        async def on_running(self, event: HassetteAppStateEvent) -> None:
            received.append(event)

    async with AppTestHarness(AppRunningApp, config={"instance_name": "app_running_app"}) as harness:
        await harness.simulate_app_running()
        # Filter by harness app key — startup may emit RUNNING for the app itself
        app_key = harness.app.app_key
        my_events = [e for e in received if e.payload.data.app_key == app_key]
        # At least one from our simulate call (startup may also produce one)
        assert len(my_events) >= 1


async def test_simulate_app_stopping():
    """simulate_app_stopping fires on_app_stopping handler."""
    calls: list[Any] = []

    class AppStoppingApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_app_stopping(handler=self.on_stopping, name="app_stopping")

        async def on_stopping(self) -> None:
            calls.append(True)

    async with AppTestHarness(AppStoppingApp, config={"instance_name": "app_stopping_app"}) as harness:
        await harness.simulate_app_stopping()
        await wait_for_calls(calls, desc="app_stopping handler called")


async def test_simulate_homeassistant_restart():
    """simulate_homeassistant_restart fires on_homeassistant_restart handler."""
    calls: list[Any] = []

    class HaRestartApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_homeassistant_restart(handler=self.on_restart, name="ha_restart")

        async def on_restart(self) -> None:
            calls.append(True)

    async with AppTestHarness(HaRestartApp, config={"instance_name": "ha_restart_app"}) as harness:
        await harness.simulate_homeassistant_restart()
        await wait_for_calls(calls, desc="ha_restart handler called")


async def test_simulate_homeassistant_start():
    """simulate_homeassistant_start fires on_homeassistant_start handler."""
    calls: list[Any] = []

    class HaStartApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_homeassistant_start(handler=self.on_start, name="ha_start")

        async def on_start(self) -> None:
            calls.append(True)

    async with AppTestHarness(HaStartApp, config={"instance_name": "ha_start_app"}) as harness:
        await harness.simulate_homeassistant_start()
        await wait_for_calls(calls, desc="ha_start handler called")


async def test_simulate_homeassistant_stop():
    """simulate_homeassistant_stop fires on_homeassistant_stop handler."""
    calls: list[Any] = []

    class HaStopApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_homeassistant_stop(handler=self.on_stop, name="ha_stop")

        async def on_stop(self) -> None:
            calls.append(True)

    async with AppTestHarness(HaStopApp, config={"instance_name": "ha_stop_app"}) as harness:
        await harness.simulate_homeassistant_stop()
        await wait_for_calls(calls, desc="ha_stop handler called")


async def test_simulate_hassette_service_status_typed_di():
    """Handler asserts event.payload.data.status and resource_name match expected values."""
    received: list[HassetteServiceEvent] = []

    class ServiceStatusDiApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_hassette_service_status(handler=self.on_status, name="service_status_di")

        async def on_status(self, event: HassetteServiceEvent) -> None:
            received.append(event)

    async with AppTestHarness(ServiceStatusDiApp, config={"instance_name": "service_status_di_app"}) as harness:
        await harness.simulate_hassette_service_status("SyntheticTestService", ResourceStatus.FAILED)
        # Filter by sentinel resource_name to isolate from startup/teardown noise
        test_events = [e for e in received if e.payload.data.resource_name == "SyntheticTestService"]
        assert len(test_events) == 1
        assert test_events[0].payload.data.status == ResourceStatus.FAILED
        assert test_events[0].payload.data.resource_name == "SyntheticTestService"


async def test_simulate_app_state_changed_typed_di():
    """Handler asserts event.payload.data.app_key matches harness app key."""
    received: list[HassetteAppStateEvent] = []

    class AppStateDiApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await self.bus.on_app_state_changed(handler=self.on_state, name="app_state_di")

        async def on_state(self, event: HassetteAppStateEvent) -> None:
            received.append(event)

    async with AppTestHarness(AppStateDiApp, config={"instance_name": "app_state_di_app"}) as harness:
        await harness.simulate_app_state_changed(ResourceStatus.STOPPING)
        expected_key = harness.app.app_key
        await wait_for(
            lambda: any(e.payload.data.status == ResourceStatus.STOPPING for e in received),
            desc="app_state_changed handler called",
        )
        stopping = [e for e in received if e.payload.data.status == ResourceStatus.STOPPING]
        assert stopping[0].payload.data.app_key == expected_key
