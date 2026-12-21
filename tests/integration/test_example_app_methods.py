"""Method-level unit tests for example apps, written with ``hassette.testing.make_app`` as a user would.

``docs/pages/testing/make-app.md`` points here as a worked example, so these tests use only the public
``make_app`` signature and the ``unittest.mock`` vocabulary its doubles speak.
"""

import logging
from types import ModuleType
from unittest.mock import MagicMock, create_autospec

import pytest

from hassette import entities
from hassette.models.states import LightState
from hassette.testing import make_app, make_light_state_dict, make_typed_state
from tests.support.examples import EXAMPLES_DIR, load_example_module


@pytest.fixture
def motion_lights(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return load_example_module(EXAMPLES_DIR / "motion_lights.py", monkeypatch)


@pytest.fixture
def security_monitor(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return load_example_module(EXAMPLES_DIR / "security_monitor.py", monkeypatch)


def make_light(state: str) -> MagicMock:
    """A light entity double whose state reads as *state*."""
    light = create_autospec(entities.LightEntity, instance=True)
    light.state = make_typed_state(LightState, make_light_state_dict("light.kitchen_lights", state))
    return light


async def test_motion_turns_the_light_on_at_boost_brightness(motion_lights: ModuleType) -> None:
    config = {"instance_name": "hallway", "boost_brightness": 200}
    async with make_app(motion_lights.MotionLights, config) as app:
        light = make_light("off")
        app.api.get_entity.return_value = light

        await app.on_motion_detected()

        app.api.get_entity.assert_awaited_once_with("light.kitchen_lights", entities.LightEntity)
        light.turn_on.assert_awaited_once_with(brightness=200)


async def test_cleared_motion_turns_an_on_light_off(motion_lights: ModuleType) -> None:
    async with make_app(motion_lights.MotionLights, {"instance_name": "hallway"}) as app:
        light = make_light("on")
        app.api.get_entity.return_value = light

        await app.on_motion_cleared()

        light.turn_off.assert_awaited_once_with()


async def test_cleared_motion_leaves_an_off_light_alone(motion_lights: ModuleType) -> None:
    async with make_app(motion_lights.MotionLights, {"instance_name": "hallway"}) as app:
        light = make_light("off")
        app.api.get_entity.return_value = light

        await app.on_motion_cleared()

        light.turn_off.assert_not_awaited()


async def test_moisture_alert_reports_every_lock(
    security_monitor: ModuleType, caplog: pytest.LogCaptureFixture
) -> None:
    async with make_app(security_monitor.SecurityMonitor, {"instance_name": "security"}) as app:
        app.states.lock.items.return_value = [("lock.front_door", MagicMock(value="locked"))]

        with caplog.at_level(logging.INFO):
            app.on_moisture_detected()

    assert "ALERT: Moisture detected" in caplog.text
    assert "lock.front_door: locked" in caplog.text
