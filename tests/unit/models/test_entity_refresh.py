"""``BaseEntity.refresh()`` rebuilds the state as the class the entity declares, as ``get_entity`` does."""

import pytest
from pydantic import ValidationError, model_validator

from hassette.models.entities.light import LightEntity
from hassette.models.states import LightState
from hassette.testing import FakeApi, make_light_state_dict
from tests.support.factories import make_fake_api

LIGHT = "light.kitchen"


class NarrowedLightState(LightState):
    """A narrowed light state with no ``domain`` of its own, so the state registry never picks it for a light."""

    @property
    def is_dim(self) -> bool:
        return (self.attributes.brightness or 0) < 50


class NarrowedLight(LightEntity):
    state: NarrowedLightState


class RoomLight(LightEntity):
    room: str


class RejectsDimLight(LightEntity):
    @model_validator(mode="after")
    def reject_dim(self) -> "RejectsDimLight":
        if self.attributes.brightness == 10:
            raise ValueError("too dim")
        return self


@pytest.fixture
def api() -> FakeApi:
    return make_fake_api(states=[make_light_state_dict(LIGHT, "on", brightness=200)])


async def test_refresh_replaces_and_returns_the_state(api: FakeApi) -> None:
    light = await api.get_entity(LIGHT, LightEntity)
    await api.set_state(LIGHT, "on", {"brightness": 10})

    refreshed = await light.refresh()

    assert refreshed is light.state
    assert type(refreshed) is LightState
    assert light.attributes.brightness == 10


async def test_refresh_keeps_a_narrowed_state_type(api: FakeApi) -> None:
    light = await api.get_entity(LIGHT, NarrowedLight)
    await api.set_state(LIGHT, "on", {"brightness": 10})

    refreshed = await light.refresh()

    assert type(refreshed) is NarrowedLightState
    assert refreshed.is_dim


async def test_refresh_keeps_a_subclass_required_field(api: FakeApi) -> None:
    # get_entity supplies only ``state``, so an entity with another required field has to be built by hand.
    fetched = await api.get_entity(LIGHT, LightEntity)
    light = RoomLight(state=fetched.state, room="kitchen")
    light._api = api
    await api.set_state(LIGHT, "on", {"brightness": 10})

    await light.refresh()

    assert light.attributes.brightness == 10
    assert light.room == "kitchen"


async def test_refresh_raises_on_invalid_data_and_keeps_the_old_state(api: FakeApi) -> None:
    light = await api.get_entity(LIGHT, LightEntity)
    before = light.state
    await api.set_state(LIGHT, "on", {"brightness": "junk"})

    with pytest.raises(ValidationError, match="brightness"):
        await light.refresh()

    assert light.state is before


async def test_refresh_keeps_the_old_state_when_a_model_validator_rejects_the_new_one(api: FakeApi) -> None:
    light = await api.get_entity(LIGHT, RejectsDimLight)
    before = light.state
    await api.set_state(LIGHT, "on", {"brightness": 10})

    with pytest.raises(ValidationError, match="too dim"):
        await light.refresh()

    assert light.state is before
