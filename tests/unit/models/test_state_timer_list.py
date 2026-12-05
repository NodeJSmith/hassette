"""TimerListState conversion against the state Home Assistant's timer_list entity publishes.

HA reports the number of active timers as the state. The timers themselves aren't attributes: they come from
the ``get_timers`` service, so the only domain attribute is ``supported_features``.
"""

from typing import TYPE_CHECKING, cast

from hassette.conversion import STATE_REGISTRY
from hassette.models.states import TimerListEntityFeature, TimerListState
from hassette.testing import make_state_dict

if TYPE_CHECKING:
    from hassette.events import HassStateDict

ALL_FEATURES = TimerListEntityFeature(sum(TimerListEntityFeature))


def test_timer_list_state_is_active_timer_count() -> None:
    raw = make_state_dict("timer_list.kitchen_satellite", "2", attributes={"supported_features": int(ALL_FEATURES)})

    state = STATE_REGISTRY.try_convert_state(cast("HassStateDict", raw))

    assert type(state) is TimerListState
    assert state.value == 2
    assert type(state.value) is int


def test_timer_list_supported_features_map_to_flags() -> None:
    features = TimerListEntityFeature.CREATE_TIMER | TimerListEntityFeature.PAUSE_TIMER
    raw = make_state_dict("timer_list.kitchen_satellite", "0", attributes={"supported_features": int(features)})

    state = STATE_REGISTRY.try_convert_state(cast("HassStateDict", raw))

    assert type(state) is TimerListState
    assert state.value == 0
    assert state.attributes.supports_create_timer
    assert state.attributes.supports_pause_timer
    assert not state.attributes.supports_finish_timer
