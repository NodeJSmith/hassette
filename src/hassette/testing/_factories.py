"""Tier 1 event/state factory functions.

Contains the eight public factory functions exposed via ``hassette.testing.__all__``
(``create_state_change_event``, ``create_call_service_event``, ``make_state_dict``,
``make_light_state_dict``, ``make_sensor_state_dict``, ``make_switch_state_dict``,
``make_typed_state``, ``make_full_state_change_event``) plus the non-exported helpers they
depend on (``create_hass_event``, ``new_context``, ``split_state_kwargs``, ``domain_state_dict``,
``STATE_DICT_KEYS``), and the event builders used by the harness ``simulate_*`` helpers:
``create_component_loaded_event``, ``create_homeassistant_started_event``,
``create_service_registered_event`` and ``create_hassette_message_event``.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from whenever import Instant

import hassette.utils.date_utils as date_utils
from hassette.clock import Clock
from hassette.conversion import STATE_REGISTRY
from hassette.events import (
    AnyEvent,
    CallServiceEvent,
    ComponentLoadedEvent,
    HassetteMessageEvent,
    RawStateChangeEvent,
    ServiceRegisteredEvent,
    create_event_from_hass,
)
from hassette.exceptions import HassetteNotInitializedError
from hassette.types import StateT

if TYPE_CHECKING:
    from hassette.events import HassContextDict, HassEventEnvelopeDict, HassStateDict

STATE_DICT_KEYS = frozenset({"last_changed", "last_updated", "last_reported", "context"})


def new_context() -> "HassContextDict":
    """Return a fresh Home Assistant context dict with a random id and no parent or user."""
    return {"id": str(uuid4()), "parent_id": None, "user_id": None}


def utc_stamp(instant: Instant) -> str:
    """Format ``instant`` the way Home Assistant stamps ``last_updated``: UTC, fixed six-digit microseconds.

    Home Assistant always sends ``+00:00``, so every harness stamp does too, whatever the clock's zone.
    """
    return instant.to_fixed_offset().format_iso(unit="microsecond")


def clock_stamp(clock: Clock) -> str:
    """Return ``clock``'s current time as a Home Assistant stamp (see ``utc_stamp``).

    The harness stamps seeded and simulated states this way, reading its own clock rather than the
    ``Hassette`` instance in context, so the stamp doesn't depend on which context the test body runs in.
    """
    return utc_stamp(clock.now().to_instant())


def default_timestamp() -> str:
    """Return the default UTC ISO timestamp (see ``utc_stamp``) for a factory-built state or event.

    Reads the harness clock when a ``Hassette`` instance is in context. Without one (a factory called
    standalone) it falls back to wall time, read through the same ``Clock`` class production uses. This is the
    one place that falls back; production reads of ``date_utils.now()`` raise.
    """
    try:
        return utc_stamp(date_utils.now().to_instant())
    except HassetteNotInitializedError:
        return utc_stamp(Clock().now().to_instant())


def create_hass_event(event_type: str, data: dict[str, Any], *, time_fired: str | None = None) -> Any:
    """Build a HassEventEnvelopeDict envelope and delegate to create_event_from_hass.

    Args:
        event_type: The HA event type string (e.g., "state_changed", "call_service").
        data: The event data dict specific to the event type.
        time_fired: ISO timestamp for the event. Defaults to ``default_timestamp()``.

    Returns:
        The typed Event produced by create_event_from_hass.
    """
    envelope: HassEventEnvelopeDict = {
        "id": 1,  # Discarded by create_event_from_hass; present only to satisfy HassEventEnvelopeDict shape
        "type": "event",
        "event": {
            "event_type": event_type,
            "data": data,
            "origin": "LOCAL",
            "time_fired": default_timestamp() if time_fired is None else time_fired,
            "context": new_context(),
        },
    }
    return create_event_from_hass(envelope)


def create_state_change_event(
    *,
    entity_id: str,
    old_value: Any,
    new_value: Any,
    old_attrs: dict[str, Any] | None = None,
    new_attrs: dict[str, Any] | None = None,
    timestamp: str | None = None,
) -> RawStateChangeEvent:
    """Create a state change event for testing.

    Pass ``None`` for ``old_value`` or ``new_value`` to simulate entity creation or removal
    (produces ``None`` for that state dict, not ``{"state": None, ...}``).

    Args:
        entity_id: The entity that changed.
        old_value: Previous state value, or ``None`` for an entity that didn't exist.
        new_value: New state value, or ``None`` for a removed entity.
        old_attrs: Previous attributes.
        new_attrs: New attributes.
        timestamp: ISO timestamp used for both states' ``last_changed`` and ``last_updated`` and for the
            event's ``time_fired``. Defaults to ``default_timestamp()``.
    """
    stamp = default_timestamp() if timestamp is None else timestamp
    old_state = (
        make_state_dict(
            entity_id,
            str(old_value),
            attributes=old_attrs,
            last_changed=stamp,
            last_updated=stamp,
        )
        if old_value is not None
        else None
    )
    new_state = (
        make_state_dict(
            entity_id,
            str(new_value),
            attributes=new_attrs,
            last_changed=stamp,
            last_updated=stamp,
        )
        if new_value is not None
        else None
    )
    return make_full_state_change_event(entity_id, old_state, new_state, time_fired=stamp)


def create_call_service_event(
    *,
    domain: str,
    service: str,
    service_data: dict[str, Any] | None = None,
) -> CallServiceEvent:
    """Create a call service event for testing."""
    event = create_hass_event(
        "call_service",
        {"domain": domain, "service": service, "service_data": service_data or {}},
    )
    assert isinstance(event, CallServiceEvent)
    return event


def create_hassette_message_event(message: str, data: Mapping[str, Any] | None = None) -> HassetteMessageEvent:
    """Create a hassette_message event, as hass-hassette's ``hassette.send`` action fires it.

    Args:
        message: The message's ``name`` (e.g. "tracker_done").
        data: The message's ``data`` mapping. ``None`` sends ``{}``, as the action does when ``data`` is omitted.

    Returns:
        HassetteMessageEvent instance.
    """
    event = create_hass_event("hassette_message", {"name": message, "data": dict(data or {})})
    assert isinstance(event, HassetteMessageEvent)
    return event


def create_component_loaded_event(
    component: str,
) -> ComponentLoadedEvent:
    """Create a component_loaded event for testing.

    Args:
        component: The component name (e.g., "mqtt", "zwave").

    Returns:
        ComponentLoadedEvent instance.
    """
    event = create_hass_event("component_loaded", {"component": component})
    assert isinstance(event, ComponentLoadedEvent)
    return event


def create_homeassistant_started_event() -> AnyEvent:
    """Create a homeassistant_started event for testing. Home Assistant sends it with no data."""
    return create_hass_event("homeassistant_started", {})


def create_service_registered_event(
    domain: str,
    service: str,
) -> ServiceRegisteredEvent:
    """Create a service_registered event for testing.

    Args:
        domain: The service domain (e.g., "light").
        service: The service name (e.g., "turn_on").

    Returns:
        ServiceRegisteredEvent instance.
    """
    event = create_hass_event("service_registered", {"domain": domain, "service": service})
    assert isinstance(event, ServiceRegisteredEvent)
    return event


def make_state_dict(
    entity_id: str,
    state: str,
    attributes: dict[str, Any] | None = None,
    last_changed: str | None = None,
    last_updated: str | None = None,
    last_reported: str | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Factory for creating state dictionary in Home Assistant format.

    Args:
        entity_id: The entity ID (e.g., "light.kitchen")
        state: The state value (e.g., "on", "off", "25.5")
        attributes: Entity attributes dict
        last_changed: ISO timestamp string
        last_updated: ISO timestamp string
        last_reported: ISO timestamp string
        context: Event context dict

    Returns:
        Dictionary matching Home Assistant state format
    """
    now = default_timestamp()
    result = {
        "entity_id": entity_id,
        "state": state,
        "attributes": attributes or {},
        "last_changed": last_changed or now,
        "last_updated": last_updated or now,
        "context": context or new_context(),
    }
    if last_reported is not None:
        result["last_reported"] = last_reported
    return result


def split_state_kwargs(kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    state_kwargs = {k: v for k, v in kwargs.items() if k in STATE_DICT_KEYS}
    extra_attrs = {k: v for k, v in kwargs.items() if k not in STATE_DICT_KEYS}
    return state_kwargs, extra_attrs


def domain_state_dict(entity_id: str, state: str, attributes: dict[str, Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Build a state dict for the ``make_*_state_dict`` domain factories.

    Seeds ``friendly_name`` from the entity id, then merges the domain's own attributes and the
    non-state-dict entries of ``kwargs`` (later keys win). State-dict keys in ``kwargs``
    (``STATE_DICT_KEYS``) are passed through to ``make_state_dict``.
    """
    state_kwargs, extra_attrs = split_state_kwargs(kwargs)
    merged = {"friendly_name": entity_id.split(".")[-1].replace("_", " ").title(), **attributes, **extra_attrs}
    return make_state_dict(entity_id, state, attributes=merged, **state_kwargs)


def make_light_state_dict(
    entity_id: str = "light.kitchen",
    state: str = "on",
    brightness: int | None = None,
    color_temp: int | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Factory for creating light state dictionary.

    Args:
        entity_id: The light entity ID
        state: "on" or "off"
        brightness: Brightness value 0-255
        color_temp: Color temperature in mireds
        **kwargs: Additional attributes or state dict fields

    Returns:
        Dictionary matching Home Assistant light state format
    """
    attributes: dict[str, Any] = {}
    if brightness is not None:
        attributes["brightness"] = brightness
    if color_temp is not None:
        attributes["color_temp"] = color_temp

    return domain_state_dict(entity_id, state, attributes, kwargs)


def make_sensor_state_dict(
    entity_id: str = "sensor.temperature",
    state: str = "25.5",
    unit_of_measurement: str | None = None,
    device_class: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Factory for creating sensor state dictionary.

    Args:
        entity_id: The sensor entity ID
        state: The sensor value as string
        unit_of_measurement: Unit string (e.g., "°C", "%")
        device_class: Device class (e.g., "temperature", "humidity")
        **kwargs: Additional attributes or state dict fields

    Returns:
        Dictionary matching Home Assistant sensor state format
    """
    attributes: dict[str, Any] = {}
    if unit_of_measurement is not None:
        attributes["unit_of_measurement"] = unit_of_measurement
    if device_class is not None:
        attributes["device_class"] = device_class

    return domain_state_dict(entity_id, state, attributes, kwargs)


def make_switch_state_dict(entity_id: str = "switch.outlet", state: str = "on", **kwargs: Any) -> dict[str, Any]:
    """Factory for creating switch state dictionary.

    Args:
        entity_id: The switch entity ID
        state: "on" or "off"
        **kwargs: Additional attributes or state dict fields

    Returns:
        Dictionary matching Home Assistant switch state format
    """
    return domain_state_dict(entity_id, state, {}, kwargs)


def make_typed_state(state_class: type[StateT], state_dict: "dict[str, Any]") -> StateT:
    """Convert a raw state dict to a typed state via the conversion pipeline.

    Replaces direct ``XState.model_validate(dict)`` calls in tests; routes through
    the conversion entry point so tests exercise the same path as production.

    Args:
        state_class: The target state model class (e.g., LightState, SensorState).
        state_dict: A raw state dict as produced by make_state_dict / make_*_state_dict.

    Returns:
        The typed state instance.
    """
    entity_id: str = state_dict.get("entity_id", "<unknown>")
    result = STATE_REGISTRY.coerce_and_construct(state_class, cast("HassStateDict", state_dict), entity_id)
    assert isinstance(result, state_class)
    return result


def make_full_state_change_event(
    entity_id: str,
    old_state: dict[str, Any] | None,
    new_state: dict[str, Any] | None,
    *,
    time_fired: str | None = None,
) -> RawStateChangeEvent:
    """Factory for creating state change events from pre-built state dicts.

    Args:
        entity_id: The entity ID
        old_state: Old state dictionary (None for new entity)
        new_state: New state dictionary (None for removed entity)
        time_fired: ISO timestamp for the event. Defaults to the harness clock's now, or wall time outside a
            harness.

    Returns:
        RawStateChangeEvent instance
    """
    event = create_hass_event(
        "state_changed",
        {"entity_id": entity_id, "old_state": old_state, "new_state": new_state},
        time_fired=time_fired,
    )
    assert isinstance(event, RawStateChangeEvent)
    return event
