"""RecordingApi.delete_entity: recorded like production, and removes the entity from the seeded states."""

import pytest

from hassette.exceptions import EntityNotFoundError
from hassette.testing import make_state_dict
from tests.support.factories import make_recording_api


async def test_delete_entity_records_call_and_removes_seeded_state():
    api = make_recording_api(states={"sensor.temp": make_state_dict(entity_id="sensor.temp", state="20")})

    await api.delete_entity("sensor.temp")

    api.assert_called("delete_entity", entity_id="sensor.temp")
    assert not await api.entity_exists("sensor.temp")


async def test_delete_entity_unseeded_raises_after_recording():
    """Production records the rejected write before raising, so the recorder does too."""
    api = make_recording_api()

    with pytest.raises(EntityNotFoundError):
        await api.delete_entity("sensor.missing")

    api.assert_called("delete_entity", entity_id="sensor.missing")
