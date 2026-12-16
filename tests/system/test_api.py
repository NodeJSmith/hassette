"""System tests for the API — real HA interactions through a running Hassette instance."""

import pytest
from whenever import Instant

from hassette.events import AnyEvent
from hassette.testing import wait_for

from .conftest import make_event_collector, make_system_config, startup_context

pytestmark = [pytest.mark.system]

ENTITY = "light.kitchen_lights"
DOMAIN = "light"


async def test_get_state_single_entity(ha_container: str, tmp_path) -> None:
    """get_state returns a state object with a matching entity_id and a bool state value."""
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        state = await hassette.api.get_state(ENTITY)
        assert state.entity_id == ENTITY
        assert isinstance(state.value, bool)


async def test_set_state_roundtrip(ha_container: str, tmp_path) -> None:
    """set_state persists and get_state reads back the new value for both 'on' and 'off'."""
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        entity = "input_boolean.test"

        await hassette.api.set_state(entity, "on")
        result_on = await hassette.api.get_state(entity)
        assert result_on.value is True

        await hassette.api.set_state(entity, "off")
        result_off = await hassette.api.get_state(entity)
        assert result_off.value is False


async def test_set_state_preserves_unnamed_attributes(ha_container: str, tmp_path) -> None:
    """A second set_state with one attribute keeps the attributes the call did not mention.

    HA's POST /api/states/{id} replaces the attribute set, so Api._set_state merges the current
    attributes client-side. This pins the merge against a real HA: if it is removed, the un-named
    attribute is dropped and this test fails. Whether the second write merges from the state cache (the first
    one's echo has landed) or from a read of the entity depends on timing here; both paths are pinned
    deterministically in tests/unit/test_api_set_state.py (``test_back_to_back_writes_read_the_entity_...``
    and ``test_write_after_the_event_lands_skips_the_read``).
    """
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        entity = "sensor.attr_merge_probe"

        await hassette.api.set_state(entity, "on", {"a": 1, "b": 2})
        await hassette.api.set_state(entity, "on", {"a": 9})

        result = await hassette.api.get_state_raw(entity)
        attrs = result.get("attributes", {})
        assert attrs.get("a") == 9, attrs
        assert attrs.get("b") == 2, attrs


async def test_fire_event_received_by_bus(ha_container: str, tmp_path) -> None:
    """fire_event causes a matching event to arrive on the bus with the expected data."""
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        bus = hassette.bus
        captured, capture = make_event_collector(AnyEvent)

        # Custom HA events are dispatched on topic "hass.event.<event_type>"
        await bus.on(topic="hass.event.custom_test_event", handler=capture, name="custom_test_event")

        await hassette.api.fire_event("custom_test_event", {"key": "value"})

        await wait_for(
            lambda: len(captured) >= 1,
            timeout=10.0,
            desc="custom_test_event received on bus",
        )

        assert len(captured) >= 1
        # For unrecognised event types the data is a plain dict on payload.data
        event_data = captured[0].payload.data  # pyright: ignore[reportAttributeAccessIssue]
        assert event_data.get("key") == "value"


async def test_render_template(ha_container: str, tmp_path) -> None:
    """render_template returns the string state of the entity."""
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        result = await hassette.api.render_template(f"{{{{ states('{ENTITY}') }}}}")
        assert isinstance(result, str)
        assert result in ("on", "off")


async def test_get_config(ha_container: str, tmp_path) -> None:
    """get_config returns a dict containing 'components' and 'unit_system' keys."""
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        ha_config = await hassette.api.get_config()
        assert isinstance(ha_config, dict)
        assert "components" in ha_config
        assert "unit_system" in ha_config


async def test_get_history(ha_container: str, tmp_path) -> None:
    """get_history returns a non-empty list after toggling the entity."""
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        # Record a timestamp before the toggle so the history window includes it
        start = Instant.now().subtract(seconds=120).format_iso()

        await hassette.api.call_service(DOMAIN, "toggle", {"entity_id": ENTITY})

        async def _history_available() -> bool:
            return bool(await hassette.api.get_history(ENTITY, start_time=start))

        await wait_for(_history_available, timeout=15.0, interval=0.5, desc="history to appear")
        history = await hassette.api.get_history(ENTITY, start_time=start)
        assert isinstance(history, list)
        assert len(history) > 0


async def test_call_service_return_response(ha_container: str, tmp_path) -> None:
    """A response-returning service parses into ServiceResponse, context included.

    ``ServiceResponse.context`` is required, so if HA ever drops it from the result envelope the
    call raises a validation error after HA has already run the service. ``weather.get_forecasts``
    is declared response-only in HA core, and the fixture's ``demo:`` integration supplies the
    weather entities.
    """
    config = make_system_config(ha_container, tmp_path)
    async with startup_context(config) as hassette:
        states = await hassette.api.get_states_raw()
        weather = sorted(s["entity_id"] for s in states if s["entity_id"].startswith("weather."))
        assert weather, "the demo integration provides no weather entities"
        entity_id = weather[0]

        resp = await hassette.api.call_service(
            "weather", "get_forecasts", target={"entity_id": entity_id}, return_response=True, type="daily"
        )

        assert resp.context.id
        forecast = resp.response.get(entity_id, {}).get("forecast")
        assert isinstance(forecast, list), resp.response
        assert forecast, resp.response
