"""Bus registration methods register synchronously and validate at call time.

Covers:
    - Every registration method returns its Subscription directly, with no warning
      (db_id coverage: test_bus_contract.py::test_db_id_set_immediately_after_on_returns)
    - ListenerIdentity.source_location is populated
    - omitted name= raises TypeError; name="" raises ListenerNameRequiredError; neither registers
"""

import warnings
from typing import TYPE_CHECKING

import pytest

from hassette.bus.listeners import Subscription
from hassette.exceptions import ListenerNameRequiredError

from .conftest import mock_add_listener

if TYPE_CHECKING:
    from hassette.bus.bus import Bus


async def handler(event: object) -> None:
    pass


# registration returns the Subscription directly


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda b: b.on(topic="test.topic", handler=handler, name="t"), id="on"),
        pytest.param(lambda b: b.on_state_change("light.kitchen", handler=handler, name="t"), id="on_state_change"),
        pytest.param(
            lambda b: b.on_attribute_change("light.kitchen", "brightness", handler=handler, name="t"),
            id="on_attribute_change",
        ),
        pytest.param(lambda b: b.on_call_service(handler=handler, name="t"), id="on_call_service"),
        pytest.param(lambda b: b.on_homeassistant_restart(handler=handler, name="t"), id="on_homeassistant_restart"),
        pytest.param(lambda b: b.on_app_running(handler=handler, name="t"), id="on_app_running"),
        pytest.param(
            lambda b: b.on_hassette_service_failed(handler=handler, name="t"),
            id="on_hassette_service_failed",
        ),
    ],
)
def test_registration_returns_subscription(bus: "Bus", call) -> None:
    """Every registration method returns a Subscription synchronously, with no warning."""
    with mock_add_listener(bus), warnings.catch_warnings():
        warnings.simplefilter("error")
        sub = call(bus)
    assert isinstance(sub, Subscription)


# Source threading — ListenerIdentity.source_location is non-empty


def test_source_location_threaded_to_listener(bus: "Bus") -> None:
    """Source location captured in public def is populated on ListenerIdentity."""
    with mock_add_listener(bus):
        sub = bus.on(topic="test.source", handler=handler, name="src_test")
        # source_location should be a non-empty "file:lineno" string
        assert sub.listener.identity.source_location, (
            "ListenerIdentity.source_location must be non-empty — "
            "the source capture must be threaded from the public def into _on_internal."
        )
        assert ":" in sub.listener.identity.source_location, (
            f"source_location should be 'file:lineno', got {sub.listener.identity.source_location!r}"
        )


def test_source_location_threaded_via_on_state_change(bus: "Bus") -> None:
    """on_state_change threads source_location into _subscribe -> _on_internal -> ListenerIdentity."""
    with mock_add_listener(bus):
        sub = bus.on_state_change("sensor.temp", handler=handler, name="src_osc")
        assert sub.listener.identity.source_location, "source_location must be non-empty"


# Fix 1 — omitted name= raises TypeError at call time; name="" raises ListenerNameRequiredError


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda bus: bus.on(topic="test.topic", handler=handler), id="on"),  # pyright: ignore[reportCallIssue]
        pytest.param(
            lambda bus: bus.on_state_change("light.kitchen", handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_state_change",
        ),
        pytest.param(
            lambda bus: bus.on_attribute_change(  # pyright: ignore[reportCallIssue]
                "light.kitchen", "brightness", handler=handler
            ),
            id="on_attribute_change",
        ),
        pytest.param(
            lambda bus: bus.on_call_service(domain="light", handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_call_service",
        ),
        pytest.param(
            lambda bus: bus.on_component_loaded(handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_component_loaded",
        ),
        pytest.param(
            lambda bus: bus.on_service_registered(handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_service_registered",
        ),
        pytest.param(
            lambda bus: bus.on_hassette_message(handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_hassette_message",
        ),
        pytest.param(
            lambda bus: bus.on_hassette_service_status(handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_hassette_service_status",
        ),
        pytest.param(
            lambda bus: bus.on_app_state_changed(handler=handler),  # pyright: ignore[reportCallIssue]
            id="on_app_state_changed",
        ),
    ],
)
def test_primary_omitted_name_raises_type_error_at_call_time(bus: "Bus", call) -> None:
    """Every Shape A primary without name= raises TypeError at call time (name has no default).

    The error is raised before any listener is built or registered.
    """
    with mock_add_listener(bus) as add_listener:
        with pytest.raises(TypeError):
            call(bus)
        add_listener.assert_not_called()


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda bus: bus.on(topic="test.topic", handler=handler, name=""), id="on"),
        pytest.param(lambda bus: bus.on_state_change("light.kitchen", handler=handler, name=""), id="on_state_change"),
        pytest.param(
            lambda bus: bus.on_attribute_change("light.kitchen", "brightness", handler=handler, name=""),
            id="on_attribute_change",
        ),
        pytest.param(lambda bus: bus.on_call_service(domain="light", handler=handler, name=""), id="on_call_service"),
        pytest.param(lambda bus: bus.on_component_loaded(handler=handler, name=""), id="on_component_loaded"),
        pytest.param(lambda bus: bus.on_service_registered(handler=handler, name=""), id="on_service_registered"),
        pytest.param(lambda bus: bus.on_hassette_message(handler=handler, name=""), id="on_hassette_message"),
        pytest.param(
            lambda bus: bus.on_hassette_service_status(handler=handler, name=""), id="on_hassette_service_status"
        ),
        pytest.param(lambda bus: bus.on_app_state_changed(handler=handler, name=""), id="on_app_state_changed"),
    ],
)
def test_primary_empty_name_raises_listener_name_required_at_call_time(bus: "Bus", call) -> None:
    """Every Shape A primary with name="" raises ListenerNameRequiredError at call time.

    The error is raised before any listener is built or registered.
    """
    with mock_add_listener(bus) as add_listener:
        with pytest.raises(ListenerNameRequiredError):
            call(bus)
        add_listener.assert_not_called()
