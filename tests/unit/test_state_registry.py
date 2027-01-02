import typing

import pytest
from pydantic import model_validator
from whenever import ZonedDateTime

from hassette.conversion import STATE_REGISTRY
from hassette.exceptions import NoDomainAnnotationError
from hassette.models.states import (
    AlertState,
    BaseState,
    BinarySensorState,
    GroupState,
    InfraredState,
    LightState,
    RadioFrequencyState,
    ScheduleState,
    TagState,
    WakeWordState,
)
from hassette.testing import make_state_dict

if typing.TYPE_CHECKING:
    from hassette.events import HassStateDict
    from hassette.testing import HassetteHarness


class CustomOuterDefinition(BaseState):
    domain: typing.Literal["custom_outer"]


class QuotedDomainState(BaseState):
    # Quoted on purpose: `from __future__ import annotations` stores every annotation as a string like this.
    domain: 'typing.Literal["custom_quoted"]'


def convert_state_dict(harness: "HassetteHarness", state_dict: "HassStateDict") -> BaseState:
    """Convert a factory-built state dict through the harness's state registry."""
    return harness.hassette.state_registry.try_convert_state(state_dict)


def convert_state(
    harness: "HassetteHarness", entity_id: str, state: str, attributes: dict[str, typing.Any]
) -> BaseState:
    """Convert a raw state dict for ``entity_id`` through the harness's state registry."""
    return convert_state_dict(harness, make_state_dict(entity_id, state, attributes))


def test_custom_class_defined_inside_function_still_returns_custom_state(
    running_harness: "HassetteHarness",
) -> None:
    """try_convert_state will return BaseState if a custom state class is defined inside a
    function and not registered.
    """
    hassette = running_harness

    # Register a custom state class for domain 'custom_domain'
    class CustomStateWithoutRegister(BaseState):
        domain: typing.Literal["custom_without_register"]

    state_dict = make_state_dict(
        "custom_without_register.test",
        "test_value",
        {"custom_attr": "value"},
        last_changed="2024-01-01T00:00:00Z",
        last_updated="2024-01-01T00:00:00Z",
    )

    value = convert_state_dict(hassette, state_dict)
    assert value is not None, "State conversion failed"
    assert type(value) is CustomStateWithoutRegister, f"CustomStateWithoutRegister BaseState, got {type(value)}"


def test_custom_class_nested_definition_returns_proper_state_after_register(
    running_harness: "HassetteHarness",
) -> None:
    """try_convert_state will return the correct custom state if the class is registered."""
    hassette = running_harness

    class CustomStateWithRegister(BaseState):
        domain: typing.Literal["custom_with_register"]

    state_dict = make_state_dict(
        "custom_with_register.test",
        "test_value",
        {"custom_attr": "value"},
        last_changed="2024-01-01T00:00:00Z",
        last_updated="2024-01-01T00:00:00Z",
    )

    hassette.hassette.state_registry.register(CustomStateWithRegister, domain="custom_with_register")
    return_value = convert_state_dict(hassette, state_dict)

    assert return_value is not None, "State conversion failed"
    assert type(return_value) is not BaseState, "Expected a specific state class, got BaseState"
    assert isinstance(return_value, CustomStateWithRegister), (
        f"Expected CustomStateWithRegister, got {type(return_value)}"
    )


def test_custom_state_defined_at_module_level_works_without_calling_register(
    running_harness: "HassetteHarness",
) -> None:
    """try_convert_state can handle custom states without calling register if they are defined at module level."""
    hassette = running_harness

    state_dict = make_state_dict(
        "custom_outer.test",
        "outer_value",
        {"outer_attr": "outer"},
        last_changed="2024-01-01T00:00:00Z",
        last_updated="2024-01-01T00:00:00Z",
    )

    return_value = convert_state_dict(hassette, state_dict)

    assert return_value is not None, "State conversion failed"
    assert type(return_value) is not BaseState, "Expected a specific state class, got BaseState"
    assert isinstance(return_value, CustomOuterDefinition), f"Expected CustomOuterDefinition, got {type(return_value)}"


def test_try_convert_state_falls_back_to_base_state_when_domain_class_fails(
    running_harness: "HassetteHarness",
) -> None:
    """try_convert_state returns BaseState when the registered domain class cannot convert the payload."""
    hassette = running_harness

    class AlwaysFailingState(BaseState):
        domain: typing.Literal["always_failing"]

        @model_validator(mode="after")
        def reject(self) -> "AlwaysFailingState":
            raise ValueError("payload rejected")

    hassette.hassette.state_registry.register(AlwaysFailingState, domain="always_failing")

    state_dict = make_state_dict(
        "always_failing.test",
        "value",
        {},
        last_changed="2024-01-01T00:00:00Z",
        last_updated="2024-01-01T00:00:00Z",
    )

    return_value = convert_state_dict(hassette, state_dict)

    assert type(return_value) is BaseState
    assert return_value.entity_id == "always_failing.test"


@pytest.mark.parametrize(
    ("entity_id", "expected_class"),
    [
        ("wake_word.openwakeword", WakeWordState),
        ("infrared.living_room_blaster", InfraredState),
        ("radio_frequency.garage_transmitter", RadioFrequencyState),
    ],
)
def test_try_convert_state_resolves_timestamp_domains_to_typed_models(
    running_harness: "HassetteHarness",
    entity_id: str,
    expected_class: type[BaseState],
) -> None:
    """Timestamp-state domains resolve to their typed model and parse the state as a ZonedDateTime."""
    hassette = running_harness

    state_dict = make_state_dict(entity_id, "2024-01-01T12:30:00.000+00:00", {})

    return_value = convert_state_dict(hassette, state_dict)

    assert type(return_value) is expected_class
    assert isinstance(return_value.value, ZonedDateTime)


def test_try_convert_state_resolves_alert_to_typed_model(
    running_harness: "HassetteHarness",
) -> None:
    """Alert states resolve to AlertState with the string state preserved."""
    hassette = running_harness

    state_dict = make_state_dict("alert.garage_door", "idle", {})

    return_value = convert_state_dict(hassette, state_dict)

    assert type(return_value) is AlertState
    assert return_value.value == "idle"


def test_try_convert_state_resolves_tag_to_typed_model(
    running_harness: "HassetteHarness",
) -> None:
    """Tag states resolve to TagState with the last-scanned timestamp and tag attributes."""
    hassette = running_harness

    state_dict = make_state_dict(
        "tag.front_door",
        "2024-01-01T12:30:00.000+00:00",
        {"tag_id": "abc-123", "last_scanned_by_device_id": "device-456"},
    )

    return_value = convert_state_dict(hassette, state_dict)

    assert type(return_value) is TagState
    assert isinstance(return_value.value, ZonedDateTime)
    assert return_value.attributes.tag_id == "abc-123"
    assert return_value.attributes.last_scanned_by_device_id == "device-456"


def test_try_convert_state_resolves_schedule_to_typed_model(
    running_harness: "HassetteHarness",
) -> None:
    """Schedule states parse next_event and keep user-defined block data in extras."""
    block = [{"from": "07:00:00", "to": "09:00:00"}]
    attributes = {"next_event": "2024-01-01T09:00:00+00:00", "monday": block}

    value = convert_state(running_harness, "schedule.weekday_mornings", "on", attributes)

    assert type(value) is ScheduleState
    assert value.value == "on"
    assert isinstance(value.attributes.next_event, ZonedDateTime)
    assert value.attributes.extras["monday"] == block


def test_try_convert_state_resolves_legacy_group_to_typed_model(
    running_harness: "HassetteHarness",
) -> None:
    """Legacy group.* states resolve to GroupState with entity_id, order, and auto."""
    members = ["light.kitchen", "light.hall"]
    attributes = {"entity_id": members, "order": 3, "auto": True}

    value = convert_state(running_harness, "group.downstairs_lights", "on", attributes)

    assert type(value) is GroupState
    assert value.attributes.entity_id == members
    assert value.attributes.order == 3
    assert value.attributes.auto is True


def test_try_convert_state_resolves_light_group_to_light_model(
    running_harness: "HassetteHarness",
) -> None:
    """UI helper light groups are light.* entities and keep resolving to LightState."""
    members = ["light.kitchen", "light.hall"]

    value = convert_state(running_harness, "light.downstairs", "on", {"entity_id": members})

    assert type(value) is LightState
    assert value.attributes.entity_id == members


def test_try_convert_state_wraps_single_string_entity_id_attribute(
    running_harness: "HassetteHarness",
) -> None:
    """Threshold and trend sensors name their one source entity as a plain string, not a list."""
    value = convert_state(running_harness, "binary_sensor.too_warm", "on", {"entity_id": "sensor.temp"})

    assert type(value) is BinarySensorState
    assert value.attributes.entity_id == ["sensor.temp"]
    assert value.is_group is False


def test_quoted_domain_annotation_registers_class() -> None:
    """A string annotation, as `from __future__ import annotations` produces, still registers the class."""
    assert QuotedDomainState.get_domain() == "custom_quoted"
    assert STATE_REGISTRY.resolve(domain="custom_quoted") is QuotedDomainState


def test_subclass_without_own_domain_stays_unregistered() -> None:
    """A subclass that only inherits `domain` must not replace its parent in the registry."""

    class NarrowedQuotedState(QuotedDomainState):
        pass

    with pytest.raises(NoDomainAnnotationError):
        NarrowedQuotedState.get_domain()
    assert NarrowedQuotedState not in STATE_REGISTRY
    assert STATE_REGISTRY.resolve(domain="custom_quoted") is QuotedDomainState


def test_classvar_domain_stays_unregistered() -> None:
    """A `ClassVar` domain is not a pydantic field, so the class is skipped rather than failing to define."""

    class ClassVarDomainState(BaseState):
        domain: typing.ClassVar[typing.Literal["custom_classvar"]] = "custom_classvar"  # pyright: ignore[reportIncompatibleVariableOverride]

    assert ClassVarDomainState not in STATE_REGISTRY
