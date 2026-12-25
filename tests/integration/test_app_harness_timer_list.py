"""An app reads a timer_list entity and drives its timers through AppTestHarness.

``self.states.timer_list`` resolves to the typed ``TimerListState``, and the ``TimerListEntity`` wrapper's
services land in ``harness.api`` with the arguments Home Assistant's ``timer_list`` services take.
"""

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.models.entities import TimerListEntity
from hassette.models.states import TimerListEntityFeature, TimerListState, TimerStatus
from hassette.testing import AppTestHarness

TIMER_LIST_ID = "timer_list.kitchen_satellite"


class TimerListConfig(AppConfig):
    """Minimal AppConfig for timer_list tests."""


class TimerListApp(App[TimerListConfig]):
    timer_list_state: object = None
    """What ``self.states.timer_list`` returned in the handler, for the test to assert on."""

    async def on_initialize(self) -> None:
        self.bus.on_state_change("sensor.trigger", handler=self.on_trigger, name="timer_list_trigger")

    async def on_trigger(self) -> None:
        self.timer_list_state = self.states.timer_list.get(TIMER_LIST_ID)

        timers = await self.api.get_entity(TIMER_LIST_ID, TimerListEntity)
        await timers.create_timer(duration={"minutes": 5}, name="Pasta")
        await timers.add_time(timer_id="t1", duration={"minutes": 1})
        await timers.pause_timer(timer_id="t1")
        await timers.get_timers(status=[TimerStatus.ACTIVE, TimerStatus.PAUSED])


async def test_timer_list_state_and_services_through_harness() -> None:
    async with AppTestHarness(TimerListApp, config={"instance_name": "timer_list_app"}) as harness:
        await harness.set_state(TIMER_LIST_ID, "1", supported_features=int(sum(TimerListEntityFeature)))

        # create_timer and get_timers ask for a response, which this app ignores.
        harness.api.set_outcome("call_service", {}, domain="timer_list")

        await harness.simulate_state_change("sensor.trigger", old_value="off", new_value="on")

        state = harness.app.timer_list_state
        assert isinstance(state, TimerListState)
        assert state.value == 1

        target = {"entity_id": TIMER_LIST_ID}
        harness.api.assert_called(
            "call_service",
            domain="timer_list",
            service="create_timer",
            target=target,
            duration={"minutes": 5},
            name="Pasta",
            return_response=True,
        )
        harness.api.assert_called(
            "call_service",
            domain="timer_list",
            service="add_time",
            target=target,
            timer_id="t1",
            duration={"minutes": 1},
        )
        harness.api.assert_called(
            "call_service", domain="timer_list", service="pause_timer", target=target, timer_id="t1"
        )
        harness.api.assert_called(
            "call_service",
            domain="timer_list",
            service="get_timers",
            target=target,
            status=[TimerStatus.ACTIVE, TimerStatus.PAUSED],
            return_response=True,
        )
