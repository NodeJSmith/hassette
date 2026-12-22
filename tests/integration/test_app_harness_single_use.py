"""``AppTestHarness`` serves one ``async with`` block and refuses every use outside it (#1338)."""

import asyncio
import inspect
from collections.abc import Callable

import pytest
from whenever import Instant

from hassette import App, AppConfig
from hassette.models.helpers import CounterRecord
from hassette.testing import AppConfigurationError, AppTestHarness

CONFIG = {"instance_name": "single_use"}

# Every property and operation but app_failures(), which stays readable by design.
USES: dict[str, Callable[[AppTestHarness], object]] = {
    "app": lambda h: h.app,
    "bus": lambda h: h.bus,
    "scheduler": lambda h: h.scheduler,
    "states": lambda h: h.states,
    "api_recorder": lambda h: h.api_recorder,
    "integration_entities": lambda h: h.integration_entities,
    "start_app": lambda h: h.start_app(),
    "set_state": lambda h: h.set_state("light.hall", "on"),
    "set_states": lambda h: h.set_states({}),
    "seed_helper": lambda h: h.seed_helper(CounterRecord(id="visits", name="Visits")),
    "advance_time": lambda h: h.advance_time(seconds=1),
    "set_time": lambda h: h.set_time(Instant.from_utc(2100, 1, 1)),
    "drain_task_bucket": lambda h: h.drain_task_bucket(),
    "simulate_state_change": lambda h: h.simulate_state_change("light.hall", old_value="off", new_value="on"),
    "simulate_attribute_change": lambda h: h.simulate_attribute_change("light.hall", "x", old_value=1, new_value=2),
    "simulate_call_service": lambda h: h.simulate_call_service("light", "turn_on"),
    "simulate_app_running": lambda h: h.simulate_app_running(),
    "simulate_button_press": lambda h: h.simulate_button_press("feed"),
    "simulate_switch_toggle": lambda h: h.simulate_switch_toggle("paused", True),
}


class IdleApp(App[AppConfig]):
    """Does nothing on its own."""


class FailsToStartApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        raise ValueError("no door")


async def refusal(use: Callable[[AppTestHarness], object], harness: AppTestHarness) -> str:
    """The message of the RuntimeError ``use`` raises, or a note that it answered."""
    try:
        result = use(harness)
        if inspect.isawaitable(result):
            await result
    except RuntimeError as exc:
        return str(exc)
    return "didn't raise"


async def assert_every_use_raises(harness: AppTestHarness, match: str) -> None:
    messages = {name: await refusal(use, harness) for name, use in USES.items()}
    assert {name: message for name, message in messages.items() if match not in message} == {}


async def test_every_use_before_entry_raises() -> None:
    harness = AppTestHarness(IdleApp, config=CONFIG)

    await assert_every_use_raises(harness, "not active")
    assert harness.app_failures() == []


async def test_every_use_after_the_block_raises() -> None:
    async with AppTestHarness(IdleApp, config=CONFIG) as harness:
        pass

    await assert_every_use_raises(harness, "closed")
    assert harness.app_failures() == []


async def test_every_use_after_a_failed_entry_raises() -> None:
    harness = AppTestHarness(FailsToStartApp, config=CONFIG)
    with pytest.raises(ValueError, match="no door"):
        async with harness:
            pytest.fail("entry should have failed")

    await assert_every_use_raises(harness, "closed")
    assert [str(exc) for exc in harness.app_failures()] == ["no door"]


async def test_the_harness_is_closed_as_soon_as_exit_begins() -> None:
    shutdown_ran = False

    class UsesHarnessAtShutdownApp(App[AppConfig]):
        async def on_shutdown(self) -> None:
            nonlocal shutdown_ran
            await assert_every_use_raises(harness, "closed")
            shutdown_ran = True

    async with AppTestHarness(UsesHarnessAtShutdownApp, config=CONFIG) as harness:
        pass

    assert shutdown_ran


async def test_the_app_and_root_are_dropped_even_when_teardown_fails() -> None:
    def broken_teardown_step() -> None:
        raise OSError("teardown broke")

    harness = AppTestHarness(IdleApp, config=CONFIG)
    with pytest.raises(OSError, match="teardown broke"):  # noqa: PT012
        async with harness:
            assert harness._scope is not None
            harness._scope.exit_stack.callback(broken_teardown_step)

    assert harness._app is None
    assert harness._harness is None


async def test_a_harness_cannot_be_entered_again_after_its_block() -> None:
    harness = AppTestHarness(IdleApp, config=CONFIG)
    async with harness:
        pass

    with pytest.raises(RuntimeError, match="only once"):
        async with harness:
            pytest.fail("the second entry should have failed")


async def test_a_harness_cannot_be_entered_inside_its_own_block() -> None:
    async with AppTestHarness(IdleApp, config=CONFIG) as harness:
        with pytest.raises(RuntimeError, match="only once"):
            async with harness:
                pytest.fail("the nested entry should have failed")
        # The refused entry leaves the open block working.
        await harness.simulate_call_service("light", "turn_on")


async def test_a_harness_cannot_be_entered_again_after_a_failed_entry() -> None:
    harness = AppTestHarness(IdleApp, config={})
    with pytest.raises(AppConfigurationError):
        await harness.__aenter__()

    await assert_every_use_raises(harness, "closed")
    with pytest.raises(RuntimeError, match="only once"):
        await harness.__aenter__()


async def test_a_harness_cannot_be_entered_while_it_is_being_entered() -> None:
    harness = AppTestHarness(IdleApp, config=CONFIG)

    first, second = await asyncio.gather(harness.__aenter__(), harness.__aenter__(), return_exceptions=True)

    assert first is harness
    assert isinstance(second, RuntimeError)
    await harness.__aexit__(None, None, None)


async def test_a_recorder_saved_in_the_block_shows_what_on_shutdown_called() -> None:
    class LightsOffApp(App[AppConfig]):
        async def on_shutdown(self) -> None:
            await self.api.turn_off("light.hall")

    async with AppTestHarness(LightsOffApp, config=CONFIG) as harness:
        recorder = harness.api_recorder
        recorder.assert_not_called("turn_off")

    recorder.assert_called("turn_off", entity_id="light.hall")
