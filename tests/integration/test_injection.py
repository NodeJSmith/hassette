# pyright: reportInvalidTypeForm=none
"""Tests for Maybe/Required annotations and custom dependency injection extractors."""

from collections.abc import Callable
from typing import Annotated, Any, TypeAliasType

import pytest

from hassette import MISSING_VALUE, A, D
from hassette.bus.injection import ParameterInjector
from hassette.di import AnnotatedMatcher, AnnotationDetails
from hassette.events import AnyEvent, CallServiceEvent, Event, RawStateChangeEvent
from hassette.exceptions import DependencyResolutionError
from hassette.models import states
from hassette.utils.type_utils import get_type_and_details, get_typed_signature
from tests.support.factories import make_hass_event

# Equivalent to `type MyStateEvent = RawStateChangeEvent` (PEP 695, 3.12+).
MyStateEvent = TypeAliasType("MyStateEvent", RawStateChangeEvent)


def get_extractor(annotation: Any) -> Callable[[Any], Any]:
    """Return the dependency extractor carried by an ``Annotated`` DI alias."""
    type_and_details = get_type_and_details(annotation)
    assert type_and_details is not None, f"{annotation!r} is not an Annotated alias"
    return type_and_details[1].extractor


def assert_injects_new_brightness(event: RawStateChangeEvent) -> Any:
    """Inject brightness from event's new state, check it matches the attribute, and return it."""

    def handler(brightness: Annotated[float, A.get_attr_new("brightness")]):
        pass

    signature = get_typed_signature(handler)
    injector = ParameterInjector(handler.__name__, signature)
    result = injector.inject_parameters(event)["brightness"]

    new_state = event.payload.data.new_state
    assert new_state is not None
    expected_brightness = new_state.get("attributes", {}).get("brightness")
    assert result == expected_brightness, f"Expected brightness {expected_brightness}, got {result}"
    return result


class TestMaybeAnnotations:
    """Test Maybe* type aliases that allow None/MISSING_VALUE."""

    def test_maybe_state_new_with_none(self, state_change_events: list[RawStateChangeEvent]):
        """Test MaybeStateNew returns None when new_state is None."""
        # Find event where new_state is None (entity removed)
        event = next((e for e in state_change_events if e.payload.data.new_state is None), None)
        assert event is not None, "No event with new_state=None found"

        extractor = get_extractor(D.MaybeStateNew[states.BaseState])
        result = extractor(event)

        assert result is None

    def test_maybe_state_new_with_value(self, state_change_events: list[RawStateChangeEvent]):
        """Test MaybeStateNew returns state when present."""
        event = next((e for e in state_change_events if e.payload.data.new_state is not None), None)
        assert event is not None, "No event with new_state found"

        extractor = get_extractor(D.MaybeStateNew[states.BaseState])
        result = extractor(event)

        assert result is not None
        assert result == event.payload.data.new_state

    def test_maybe_state_old_with_none(self, state_change_events: list[RawStateChangeEvent]):
        """Test MaybeStateOld returns None when old_state is None."""
        # Find event where old_state is None (first state)
        event = next((e for e in state_change_events if e.payload.data.old_state is None), None)
        assert event is not None, "No event with old_state=None found"

        extractor = get_extractor(D.MaybeStateOld[states.BaseState])
        result = extractor(event)

        assert result is None

    def test_maybe_state_old_with_value(self, state_change_events: list[RawStateChangeEvent]):
        """Test MaybeStateOld returns state when present."""
        event = next((e for e in state_change_events if e.payload.data.old_state is not None), None)
        assert event is not None, "No event with old_state found"

        extractor = get_extractor(D.MaybeStateOld[states.BaseState])
        result = extractor(event)

        assert result is not None
        assert result == event.payload.data.old_state

    def test_maybe_entity_id_with_value(self, state_change_events: list[RawStateChangeEvent]):
        """Test MaybeEntityId returns entity_id when present."""
        event = state_change_events[0]

        extractor = get_extractor(D.MaybeEntityId)
        result = extractor(event)

        assert result is not MISSING_VALUE
        assert result == event.payload.data.entity_id

    def test_maybe_domain_with_value(self, other_events: list[AnyEvent]):
        """Test MaybeDomain returns domain when present."""
        # Use CallServiceEvent which has domain
        call_service_event = next((e for e in other_events if isinstance(e, CallServiceEvent)), None)
        assert call_service_event is not None, "No CallServiceEvent found"

        extractor = get_extractor(D.MaybeDomain)
        result = extractor(call_service_event)

        assert result is not MISSING_VALUE
        assert result == call_service_event.payload.data.domain

    def test_absent_identity_is_injected_as_missing_value(self) -> None:
        """MaybeEntityId and MaybeDomain reach the handler as MISSING_VALUE, not its string form."""

        def handler(entity_id: D.MaybeEntityId, domain: D.MaybeDomain) -> None:
            pass

        injector = ParameterInjector(handler.__name__, get_typed_signature(handler))
        result = injector.inject_parameters(make_hass_event(event_type="custom_event", data={}))

        assert result["entity_id"] is MISSING_VALUE
        assert result["domain"] is MISSING_VALUE


class TestRequiredAnnotations:
    """Test that required (non-Maybe) annotations raise when value is None."""

    def test_state_new_raises_on_none(self, state_change_events: list[RawStateChangeEvent]):
        """Test StateNew raises DependencyResolutionError when new_state is None."""
        # Find event where new_state is None (entity removed)
        event = next((e for e in state_change_events if e.payload.data.new_state is None), None)
        assert event is not None, "No event with new_state=None found"

        extractor = get_extractor(D.StateNew[states.BaseState])

        with pytest.raises(DependencyResolutionError):
            extractor(event)

    def test_state_old_raises_on_none(self, state_change_events: list[RawStateChangeEvent]):
        """Test StateOld raises DependencyResolutionError when old_state is None."""
        # Find event where old_state is None (first state)
        event = next((e for e in state_change_events if e.payload.data.old_state is None), None)
        assert event is not None, "No event with old_state=None found"

        extractor = get_extractor(D.StateOld[states.BaseState])

        with pytest.raises(DependencyResolutionError):
            extractor(event)

    def test_entity_id_succeeds_with_value(self, state_change_events: list[RawStateChangeEvent]):
        """Test EntityId succeeds when entity_id is present."""
        event = state_change_events[0]

        extractor = get_extractor(D.EntityId)
        result = extractor(event)

        assert result is not MISSING_VALUE
        assert result == event.payload.data.entity_id

    def test_domain_succeeds_with_value(self, other_events: list[AnyEvent]):
        """Test Domain succeeds when domain is extractable."""
        call_service_event = next((e for e in other_events if isinstance(e, CallServiceEvent)), None)
        assert call_service_event is not None, "No CallServiceEvent found"

        extractor = get_extractor(D.Domain)
        result = extractor(call_service_event)

        assert result is not MISSING_VALUE
        assert result == call_service_event.payload.data.domain


class TestCustomDI:
    """Test custom dependency injection extractors."""

    def test_custom_extractor_used(self, state_change_events: list[RawStateChangeEvent]):
        """Test that a custom extractor function is used."""

        def custom_extractor(event: RawStateChangeEvent) -> str:
            return f"custom-{event.payload.data.entity_id}"

        def handler(value: Annotated[str, custom_extractor]):
            pass

        event = state_change_events[0]

        signature = get_typed_signature(handler)
        result = AnnotatedMatcher(source_type=Event).match(signature.parameters["value"])

        assert result is not None
        assert result.target_type is str
        assert result.extractor(event) == f"custom-{event.payload.data.entity_id}"

    def test_attr_new_example_works(self, state_change_events: list[RawStateChangeEvent]):
        """Test that custom extractor for attribute new value works."""
        # Find event where new_state has brightness attribute
        event = next(
            (
                e
                for e in state_change_events
                if e.payload.data.new_state and "brightness" in e.payload.data.new_state.get("attributes", {})
            ),
            None,
        )
        assert event is not None, "No event with brightness attribute in new_state found"

        assert_injects_new_brightness(event)

    def test_attr_new_return_type(self, state_change_events: list[RawStateChangeEvent]):
        """Test that custom extractor for attribute new value works."""
        # Find event where new_state has brightness attribute
        event = next(
            (
                e
                for e in state_change_events
                if e.payload.data.new_state
                and "brightness" in e.payload.data.new_state.get("attributes", {})
                and isinstance(e.payload.data.new_state.get("attributes", {}).get("brightness"), (int, float))
            ),
            None,
        )
        assert event is not None, "No event with brightness attribute in new_state found"

        result = assert_injects_new_brightness(event)

        assert isinstance(result, float), f"Expected result to be float, got {type(result)}"


class TestWholeEventInjection:
    """Test handlers that take the event itself through a wrapped annotation."""

    # AnnotatedMatcher warns about the "doc" metadata before TypeMatcher injects the event.
    @pytest.mark.filterwarnings("ignore:Invalid Annotated metadata:UserWarning")
    @pytest.mark.parametrize(
        "annotation",
        [MyStateEvent | None, Annotated[RawStateChangeEvent, "doc"]],
        ids=["alias_in_union", "annotated"],
    )
    def test_event_is_injected(self, annotation: Any, state_change_events: list[RawStateChangeEvent]):
        def handler(event):
            pass

        handler.__annotations__["event"] = annotation
        event = state_change_events[0]

        injector = ParameterInjector("test_handler", get_typed_signature(handler))

        assert injector.inject_parameters(event)["event"] is event


class TestSourceTypeLookup:
    """Test DI source-type resolution in ParameterInjector.inject_parameters."""

    def test_event_subclass_source_type_resolves(self, state_change_events: list[RawStateChangeEvent]):
        """An AnnotationDetails with source_type=RawStateChangeEvent resolves via type(event)."""

        def extractor(event: RawStateChangeEvent) -> str:
            return event.payload.data.entity_id

        def handler(entity: Annotated[str, AnnotationDetails(extractor=extractor, source_type=RawStateChangeEvent)]):
            pass

        event = state_change_events[0]
        signature = get_typed_signature(handler)
        injector = ParameterInjector(handler.__name__, signature)
        kwargs = injector.inject_parameters(event)

        assert kwargs["entity"] == event.payload.data.entity_id

    def test_unsupported_source_type_raises_clear_error(self, state_change_events: list[RawStateChangeEvent]):
        """A source_type not in available raises DependencyResolutionError with a descriptive message."""

        class UnknownSource:
            pass

        def extractor(_src: UnknownSource) -> str:
            return "unreachable"

        def handler(value: Annotated[str, AnnotationDetails(extractor=extractor, source_type=UnknownSource)]):
            pass

        event = state_change_events[0]
        signature = get_typed_signature(handler)
        injector = ParameterInjector(handler.__name__, signature)

        with pytest.raises(DependencyResolutionError, match="no source available for type 'UnknownSource'"):
            injector.inject_parameters(event)
