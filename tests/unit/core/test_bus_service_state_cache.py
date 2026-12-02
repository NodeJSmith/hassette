"""BusService.apply_to_state_cache: which events reach StateProxy, and what a failed write does (#4563)."""

from unittest.mock import AsyncMock, Mock

import pytest

from hassette.core.bus_service import BusService
from hassette.testing import make_full_state_change_event, make_light_state_dict
from tests.support.factories import make_bus_service_with_mock_executor, make_hass_event, make_hassette_event
from tests.support.mock_hassette import make_mock_hassette


def light_on_event():
    return make_full_state_change_event("light.kitchen", None, make_light_state_dict("light.kitchen", "on"))


@pytest.fixture
def proxy() -> Mock:
    return Mock(apply_state_change=AsyncMock())


@pytest.fixture
def bus_service(proxy: Mock) -> BusService:
    hassette = make_mock_hassette(sealed=False)
    hassette.try_state_proxy = Mock(return_value=proxy)
    service, _ = make_bus_service_with_mock_executor(hassette)
    return service


async def test_state_changed_event_is_applied(bus_service: BusService, proxy: Mock) -> None:
    event = light_on_event()

    await bus_service.apply_to_state_cache(event)

    proxy.apply_state_change.assert_awaited_once_with(event)


@pytest.mark.parametrize(
    "event",
    [make_hass_event(event_type="call_service", data={}), make_hassette_event()],
    ids=["other_hass_event", "hassette_event"],
)
async def test_other_events_are_not_applied(bus_service: BusService, proxy: Mock, event) -> None:
    await bus_service.apply_to_state_cache(event)

    proxy.apply_state_change.assert_not_awaited()


async def test_no_state_proxy_is_skipped(bus_service: BusService, proxy: Mock) -> None:
    bus_service.hassette.try_state_proxy = Mock(return_value=None)  # pyright: ignore[reportAttributeAccessIssue]

    await bus_service.apply_to_state_cache(light_on_event())

    proxy.apply_state_change.assert_not_awaited()


async def test_failed_write_is_logged_not_raised(
    bus_service: BusService, proxy: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    proxy.apply_state_change.side_effect = RuntimeError("boom")

    await bus_service.apply_to_state_cache(light_on_event())

    assert "Could not apply state change for light.kitchen" in caplog.text
