"""The state cache holds a state_changed event's new state before any handler for that event runs (#4563).

Handlers here read ``StateProxy.get_state`` — what ``self.states`` reads — on the entity topic, a domain wildcard,
and the base topic, over repeated events and a removal.
"""

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness, make_full_state_change_event, make_light_state_dict, wait_for
from hassette.types import Topic
from tests.support.harness import send_and_wait

if TYPE_CHECKING:
    from hassette.testing import HassetteHarness

ENTITY_ID = "light.probe_office"
MEETING_ENTITY = "input_boolean.meeting"
EVENT_COUNT = 5


def light_at(second: int) -> dict[str, Any]:
    """A light state that toggles on/off and whose ``last_updated`` grows with ``second``.

    The entity and wildcard probes use ``on_state_change``, which skips attribute-only changes, so the state toggles.
    StateProxy only accepts a strictly newer ``last_updated``, so the timestamp grows. The stamps are fixed-width ISO
    strings, so comparing them as strings orders them by time.
    """
    stamp = f"2026-12-02T12:00:{second:02d}+00:00"
    return make_light_state_dict(
        ENTITY_ID, "on" if second % 2 else "off", brightness=second, last_updated=stamp, last_changed=stamp
    )


async def register_readers(harness: "HassetteHarness") -> dict[str, list[tuple[Any, Any]]]:
    """Register one handler per route; each records (event's new state, cached state) for ENTITY_ID."""
    seen: dict[str, list[tuple[Any, Any]]] = {"entity": [], "wildcard": [], "base": []}

    def make_recorder(route: str):
        async def handler(event: RawStateChangeEvent) -> None:
            if event.payload.data.entity_id != ENTITY_ID:
                return
            seen[route].append((event.payload.data.new_state, harness.hassette.state_proxy.get_state(ENTITY_ID)))

        return handler

    await harness.bus.on_state_change(ENTITY_ID, handler=make_recorder("entity"), name="probe_entity")
    await harness.bus.on_state_change("light.*", handler=make_recorder("wildcard"), name="probe_wildcard")
    await harness.bus.on(topic=Topic.HASS_EVENT_STATE_CHANGED, handler=make_recorder("base"), name="probe_base")
    return seen


async def test_handlers_on_every_route_read_at_least_their_own_state(
    hassette_with_state_proxy: "HassetteHarness",
) -> None:
    """Events arrive back to back, so a handler may see a later event's state; never an earlier one."""
    harness = hassette_with_state_proxy
    await send_and_wait(harness, ENTITY_ID, None, light_at(0))  # cache the entity before any probe listens
    seen = await register_readers(harness)

    for i in range(1, EVENT_COUNT + 1):
        await harness.send_event(make_full_state_change_event(ENTITY_ID, light_at(i - 1), light_at(i)))

    await wait_for(lambda: all(len(calls) == EVENT_COUNT for calls in seen.values()), desc="every handler ran")
    for route, calls in seen.items():
        for event_new_state, cached in calls:
            assert cached is not None
            assert cached["last_updated"] >= event_new_state["last_updated"], f"{route} handler read a stale cache"


async def test_handlers_on_every_route_see_a_removal(hassette_with_state_proxy: "HassetteHarness") -> None:
    """A removal (``new_state`` None) is gone from the cache when handlers run: each records (None, None)."""
    harness = hassette_with_state_proxy
    await send_and_wait(harness, ENTITY_ID, None, light_at(0))
    seen = await register_readers(harness)

    await harness.send_event(make_full_state_change_event(ENTITY_ID, light_at(0), None))

    await wait_for(lambda: all(len(calls) == 1 for calls in seen.values()), desc="every handler ran")
    for route, calls in seen.items():
        assert calls == [(None, None)], f"{route} handler still saw the removed entity"


async def test_failed_cache_write_still_dispatches(
    hassette_with_state_proxy: "HassetteHarness", monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache write that raises is logged by BusService; every handler still gets the event."""
    harness = hassette_with_state_proxy
    await send_and_wait(harness, ENTITY_ID, None, light_at(0))
    seen = await register_readers(harness)
    monkeypatch.setattr(harness.hassette.state_proxy, "apply_state_change", AsyncMock(side_effect=RuntimeError("boom")))

    await harness.send_event(make_full_state_change_event(ENTITY_ID, light_at(0), light_at(1)))

    await wait_for(lambda: all(len(calls) == 1 for calls in seen.values()), desc="every handler ran")
    for route, calls in seen.items():
        event_new_state, _ = calls[0]
        assert event_new_state["last_updated"] == light_at(1)["last_updated"], f"{route} handler missed the event"


class MeetingChipApp(App[AppConfig]):
    """Re-reads the triggering entity through ``self.states`` inside its handler."""

    seen: list[Any]

    async def on_initialize(self) -> None:
        self.seen = []
        await self.bus.on_state_change(MEETING_ENTITY, handler=self.on_meeting, name="meeting_chip")

    async def on_meeting(self) -> None:
        state = self.states.get(MEETING_ENTITY)
        self.seen.append(state.value if state else None)


async def test_app_handler_reads_the_new_state_from_self_states() -> None:
    """An app's state-change handler re-reading its entity through ``self.states`` sees each new value."""
    async with AppTestHarness(MeetingChipApp, config={"instance_name": "meeting_chip"}) as harness:
        await harness.set_state(MEETING_ENTITY, "on")

        await harness.simulate_state_change(MEETING_ENTITY, old_value="on", new_value="off")
        await harness.simulate_state_change(MEETING_ENTITY, old_value="off", new_value="on")

        assert harness.app.seen == [False, True]
