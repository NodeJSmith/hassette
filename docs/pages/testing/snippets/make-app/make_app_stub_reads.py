from unittest.mock import create_autospec

from hassette import App, AppConfig, entities
from hassette.models.states import LightState
from hassette.testing import (
    make_app,
    make_light_state_dict,
    make_typed_state,
)


class NightLight(App[AppConfig]):
    async def dim_if_on(self):
        state = self.states.light.get("light.hallway")
        if state is None or not state.value:
            return
        light = await self.api.get_entity(
            "light.hallway", entities.LightEntity
        )
        await light.turn_on(brightness=40)


async def test_dims_a_light_that_is_on():
    async with make_app(NightLight, {"instance_name": "night"}) as app:
        # --8<-- [start:stub_state]
        state_dict = make_light_state_dict("light.hallway", "on")
        app.states.light.get.return_value = make_typed_state(
            LightState, state_dict
        )
        # --8<-- [end:stub_state]
        # --8<-- [start:stub_entity]
        light = create_autospec(entities.LightEntity, instance=True)
        app.api.get_entity.return_value = light
        # --8<-- [end:stub_entity]

        await app.dim_if_on()

        light.turn_on.assert_awaited_once_with(brightness=40)
