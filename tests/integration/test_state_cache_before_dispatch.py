"""The state cache holds a state_changed event's new state before any handler for that event runs (#4563).

Handlers here read ``StateProxy.get_state`` — what ``self.states`` reads — on the entity topic, a domain wildcard,
and the base topic, over repeated events and a removal.
"""

from typing import TYPE_CHECKING, Any

import pytest

from hassette.events import RawStateChangeEvent
from hassette.testing import make_full_state_change_event, make_light_state_dict, wait_for
from hassette.types import Topic
from tests.support.harness import send_and_wait

if TYPE_CHECKING:
    from hassette.testing import HassetteHarness

ENTITY_ID = "light.probe_office"
EVENT_COUNT = 5

pytestmark = pytest.mark.xfail(strict=True, reason="#4563: the cache is written by a listener racing the others")


def light_at(second: int, brightness: int) -> dict[str, Any]:
    """A light state whose ``last_updated`` increases with ``second``, so StateProxy accepts each as newer."""
    stamp = f"2026-12-02T12:00:{second:02d}+00:00"
    return make_light_state_dict(ENTITY_ID, "on", brightness=brightness, last_updated=stamp, last_changed=stamp)


async def register_readers(harness: "HassetteHarness") -> dict[str, list[tuple[Any, Any]]]:
    """Register one handler per route; each records (event's new state, cached state) for ENTITY_ID."""
    seen: dict[str, list[tuple[Any, Any]]] = {"entity": [], "wildcard": [], "base": []}

    def recorder(route: str):
        async def handler(event: RawStateChangeEvent) -> None:
            if event.payload.data.entity_id != ENTITY_ID:
                return
            seen[route].append((event.payload.data.new_state, harness.hassette.state_proxy.get_state(ENTITY_ID)))

        return handler

    await harness.bus.on_state_change(ENTITY_ID, handler=recorder("entity"), name="probe_entity")
    await harness.bus.on_state_change("light.*", handler=recorder("wildcard"), name="probe_wildcard")
    await harness.bus.on(topic=Topic.HASS_EVENT_STATE_CHANGED, handler=recorder("base"), name="probe_base")
    return seen


async def test_handlers_on_every_route_read_the_new_state(hassette_with_state_proxy: "HassetteHarness") -> None:
    harness = hassette_with_state_proxy
    await send_and_wait(harness, ENTITY_ID, None, light_at(0, 0))
    seen = await register_readers(harness)

    previous = light_at(0, 0)
    for i in range(1, EVENT_COUNT + 1):
        new_state = light_at(i, i * 10)
        await harness.send_event(make_full_state_change_event(ENTITY_ID, previous, new_state))
        previous = new_state

    await wait_for(lambda: all(len(calls) == EVENT_COUNT for calls in seen.values()), desc="every handler ran")
    for route, calls in seen.items():
        for event_new_state, cached in calls:
            assert cached == event_new_state, f"{route} handler read a stale cache"


async def test_handlers_on_every_route_see_a_removal(hassette_with_state_proxy: "HassetteHarness") -> None:
    harness = hassette_with_state_proxy
    await send_and_wait(harness, ENTITY_ID, None, light_at(0, 0))
    seen = await register_readers(harness)

    await harness.send_event(make_full_state_change_event(ENTITY_ID, light_at(0, 0), None))

    await wait_for(lambda: all(len(calls) == 1 for calls in seen.values()), desc="every handler ran")
    for route, calls in seen.items():
        assert calls == [(None, None)], f"{route} handler still saw the removed entity"
