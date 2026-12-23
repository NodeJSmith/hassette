"""Unit tests that RecordingApi records a call's arguments as they were when the call was made."""

import threading
from types import MappingProxyType

import pytest

from tests.support.factories import make_recording_api


@pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("call_service", ("light", "turn_on")),
        ("turn_on", ("light.kitchen",)),
        ("turn_off", ("light.kitchen",)),
        ("toggle", ("light.kitchen",)),
    ],
)
async def test_service_data_is_detached_from_caller(method: str, args: tuple[str, ...], sync: bool):
    """Changing a nested service-data value after the call does not change the recording."""
    api = make_recording_api()
    color = [255, 0, 0]
    if sync:
        getattr(api.sync, method)(*args, rgb_color=color)
    else:
        await getattr(api, method)(*args, rgb_color=color)
    color.append(99)
    assert api.calls[0].kwargs["rgb_color"] == [255, 0, 0]


async def test_read_only_mapping_in_service_data_is_recorded_as_dict():
    """A MappingProxyType, which deepcopy rejects, records as the dict Home Assistant would receive."""
    api = make_recording_api()
    preset = MappingProxyType({"rgb_color": (255, 0, 0)})
    await api.turn_on("light.kitchen", presets=[preset])
    assert api.calls[0].kwargs["presets"] == [{"rgb_color": (255, 0, 0)}]
    assert type(api.calls[0].kwargs["presets"][0]) is dict


async def test_uncopyable_argument_raises_and_records_nothing():
    """A value that can't be copied raises, as Home Assistant's JSON transport would for the same payload."""
    api = make_recording_api()
    with pytest.raises(TypeError):
        await api.fire_event("my_event", {"lock": threading.Lock()})
    assert api.calls == []


async def test_call_service_target_dict_is_copied():
    """call_service records a copy of target; mutating the original does not change the recording."""
    api = make_recording_api()
    target = {"entity_id": "light.kitchen"}
    await api.call_service("light", "turn_on", target=target)
    # Mutate the original dict after the call
    target["entity_id"] = "light.other"
    recorded_target = api.calls[0].kwargs["target"]
    assert recorded_target == {"entity_id": "light.kitchen"}, (
        "Recorded target was mutated — call_service must copy target at record time"
    )


async def test_call_service_mixed_mapping_target_recorded_as_deep_copied_dict():
    """A non-dict Mapping target mixing single IDs and lists is recorded as a deep-copied plain dict (#2831)."""
    api = make_recording_api()
    areas = ["kitchen", "hall"]
    await api.call_service("light", "turn_on", target=MappingProxyType({"entity_id": "light.porch", "area_id": areas}))
    areas.append("garage")
    recorded_target = api.calls[0].kwargs["target"]
    assert type(recorded_target) is dict
    assert recorded_target == {"entity_id": "light.porch", "area_id": ["kitchen", "hall"]}


async def test_set_state_attributes_dict_is_copied():
    """set_state records a copy of attributes; mutating the original does not change the recording."""
    api = make_recording_api()
    attributes = {"brightness": 200}
    await api.set_state("light.kitchen", "on", attributes)
    # Mutate the original after the call
    attributes["brightness"] = 50
    recorded_attrs = api.calls[0].kwargs["attributes"]
    assert recorded_attrs == {"brightness": 200}, (
        "Recorded attributes was mutated — set_state must copy attributes at record time"
    )


async def test_fire_event_event_data_dict_is_copied():
    """fire_event records a copy of event_data; mutating the original does not change the recording."""
    api = make_recording_api()
    event_data = {"zone": "kitchen"}
    await api.fire_event("my_event", event_data)
    # Mutate the original after the call
    event_data["zone"] = "bedroom"
    recorded_event_data = api.calls[0].kwargs["event_data"]
    assert recorded_event_data == {"zone": "kitchen"}, (
        "Recorded event_data was mutated — fire_event must copy event_data at record time"
    )
