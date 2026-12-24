"""Tests for BaseState.time_since_last_change/update/report properties."""

import pytest
from whenever import TimeDelta, ZonedDateTime

from hassette.models.states.light import LightState
from hassette.testing import ManualClock, make_light_state_dict
from tests.support.helpers import use_instance_clock

FIXED_NOW = ZonedDateTime(2026, 7, 6, 12, 0, 0, tz="UTC")
TEN_MINUTES_AGO = FIXED_NOW.subtract(minutes=10)


@pytest.fixture(autouse=True)
def _freeze_now():
    with use_instance_clock(ManualClock(FIXED_NOW, tz="UTC")):
        yield


class TestTimeSinceLastChange:
    def test_returns_elapsed_time(self) -> None:
        data = make_light_state_dict(last_changed=TEN_MINUTES_AGO.format_iso())
        state = LightState.model_validate(data)
        assert state.time_since_last_change == TimeDelta(minutes=10)

    def test_returns_none_when_timestamp_is_none(self) -> None:
        data = make_light_state_dict()
        data["last_changed"] = None
        state = LightState.model_validate(data)
        assert state.time_since_last_change is None


class TestTimeSinceLastUpdate:
    def test_returns_elapsed_time(self) -> None:
        data = make_light_state_dict(last_updated=TEN_MINUTES_AGO.format_iso())
        state = LightState.model_validate(data)
        assert state.time_since_last_update == TimeDelta(minutes=10)

    def test_returns_none_when_timestamp_is_none(self) -> None:
        data = make_light_state_dict()
        data["last_updated"] = None
        state = LightState.model_validate(data)
        assert state.time_since_last_update is None


class TestTimeSinceLastReport:
    def test_returns_elapsed_time(self) -> None:
        data = make_light_state_dict(last_reported=TEN_MINUTES_AGO.format_iso())
        state = LightState.model_validate(data)
        assert state.time_since_last_report == TimeDelta(minutes=10)

    def test_returns_none_when_timestamp_is_none(self) -> None:
        data = make_light_state_dict()
        state = LightState.model_validate(data)
        assert state.time_since_last_report is None
